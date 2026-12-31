"""Independent scheduler. No request or streaming connection owns an execution."""

import asyncio
import logging
from contextlib import suppress

import psycopg

from ..agent.context import dump
from ..agent.guard import protection
from ..agent.models import Settings, create_model
from ..agent.review import Outcome, Review, review_book
from ..tools.revisions import BookContext
from ..workspace import BookWorkspace
from .checkpoint import RunSaver
from .inbox import ReconsiderError, SuspendedError
from .ledger import limit
from .management import management
from .policy import context_policy, summarization, task_audit
from .sessions import LEASE_SECONDS, LostLeaseError, Run, Sessions
from .task_tools import question_tool, task_tools
from .team import Team

SCAN_INTERVAL = 2
HEARTBEAT = LEASE_SECONDS // 3
logger = logging.getLogger(__name__)


class Scheduler:
    def __init__(
        self,
        space: BookWorkspace,
        tenant: str,
        settings: Settings,
        model_factory=create_model,
    ):
        self.store = Sessions(space.repository, tenant)
        self.space = space
        self.settings = settings
        self.model_factory = model_factory
        self.slots = {
            m.id: asyncio.Semaphore(m.max_concurrency_per_tenant)
            for m in settings.models
        }
        self.wake = asyncio.Event()
        self.active = {}
        self.stopping = False

    def publish(self, run, state, outcome):
        from .report import publish

        publish(self, run, state, outcome)

    async def execute(self, run: Run):
        publication = (run.checkpoint or {}).get("publication")
        selection = (
            None
            if publication
            else self.settings.resolve(
                main=run.model_id,
                compression=run.compression_model_id,
                subagent=run.subagent_model_id,
            )
        )
        book = BookContext(
            self.space, self.store.tenant, next(iter(run.book_ids), None)
        )
        team = await asyncio.to_thread(Team, self, run, selection, book, None)
        books = {k: d.book for k, d in team.drafts.items()}
        state = Review(
            team.draft.book if team.draft else book,
            team.draft.base.version if team.draft else "",
            run.mode,
            team=team,
            books=books,
        )
        if publication:
            outcome = Outcome.model_validate(publication)
            state.context.seen = run.checkpoint.get("context", {}).get("seen", 0)
            state.events = outcome.events
            await asyncio.to_thread(self.publish, run, state, outcome)
            return
        try:
            await team.start()
            await self.run_parent(run, state, selection)
        finally:
            await team.close()

    async def run_parent(self, run, state, selection):
        spec = selection.main
        saver = RunSaver(self.store, run, state)
        history = []
        for item in await asyncio.to_thread(self.store.previous, run):
            prompt = item["prompt"]
            if item["instructions"]:
                prompt += "\n用户补充要求与答复（问题文字仅为引用）：" + dump(
                    item["instructions"]
                )
            history.extend(
                [
                    {"role": "user", "content": prompt},
                    {"role": "assistant", "content": item["summary"]},
                ]
            )

        model = await asyncio.to_thread(self.model_factory, spec)
        tools = task_tools(self.store, run, state.context)
        from .scope import library_tool

        tools.append(library_tool(self.store, run))
        tools.extend(management(state.team, state))
        if run.autonomy != "automatic":
            tools.append(question_tool(self.store, run))
        prompt = (
            f"个人偏好（仅供参考，本轮要求优先，不扩大工具权限）{dump(run.preferences)}\n本轮要求：{run.prompt}"
            if run.preferences
            else run.prompt
        )
        outcome = await review_book(
            spec,
            model,
            prompt,
            mode=run.mode,
            max_children=await asyncio.to_thread(limit, self.store),
            instructions=self.settings.instructions,
            state=state,
            saver=saver,
            history=history,
            middleware=[
                summarization(
                    self, model, spec, selection.compression, self.store.heartbeat, run
                ),
                context_policy(self, run, state, selection, prompt),
                protection(state),
                task_audit(state, tools, self.store, run),
            ],
            extra_tools=tools,
        )
        try:
            await asyncio.to_thread(self.publish, run, state, outcome)
        except ReconsiderError:
            await asyncio.to_thread(self.store.inbox.reconsider, run)

    async def supervise(self, run):
        worker = asyncio.create_task(self.execute(run))
        try:
            while not worker.done():
                done, _ = await asyncio.wait([worker], timeout=HEARTBEAT)
                if not done:
                    await asyncio.to_thread(self.store.heartbeat, run)
            await worker
        except (LostLeaseError, SuspendedError):
            pass
        except Exception as exc:
            # Provider errors may include private request data.
            with suppress(LostLeaseError, psycopg.Error):
                await asyncio.to_thread(self.store.pause_error, run, type(exc).__name__)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            self.active.pop(run.lease, None)
            self.wake.set()

    async def serve(self):
        try:
            while not self.stopping:
                self.wake.clear()
                try:
                    run = await asyncio.to_thread(self.store.claim)
                    if run:
                        self.active[run.lease] = (
                            run,
                            asyncio.create_task(self.supervise(run)),
                        )
                        continue
                except psycopg.Error as exc:
                    logger.warning("Queue unavailable: %s", type(exc).__name__)
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.wake.wait(), SCAN_INTERVAL)
        finally:
            active = list(self.active.values())
            tasks = [task for _, task in active]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for run, _ in active:
                with suppress(LostLeaseError, psycopg.Error):
                    await asyncio.to_thread(self.store.release, run)
            self.active.clear()

    async def control(self, key, action):
        active = list(self.active.values())
        target = await asyncio.to_thread(self.store.control, key, action)
        if action != "resume":
            for run, task in active:
                if run.id == key:
                    task.cancel()
        self.wake.set()
        return target
