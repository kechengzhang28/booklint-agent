"""Lease-scoped supervisors. Waiting never holds a model slot."""

import asyncio
import contextvars
from contextlib import suppress
from dataclasses import replace

from langchain_core.messages import AIMessage, HumanMessage

from ..storage import StorageError
from .ledger import ACTIVE, Ledger, compact, failure, limit
from .proposals import Draft
from .sessions import LostLeaseError
from .worker import perform


class Team:
    def __init__(self, scheduler, run, selection, book, current):
        self.scheduler = scheduler
        self.run = run
        self.selection = selection
        self.ledger = Ledger(scheduler.store, run)
        self.drafts = {}
        self.failed = {}
        self.draft = None
        self.deliveries = run.deliveries or {}
        self.bases = (run.checkpoint or {}).get("bases", {})
        for key in run.book_ids if run.book_ids is not None else [run.book_id]:
            if key in self.deliveries:
                continue
            target = replace(book, book_id=key)
            try:
                frame = current if current and key == book.book_id else target.load()
                if frame.version != self.bases.get(key, frame.version):
                    self.failed[key] = "version_changed"
                    continue
                self.drafts[key] = Draft(self.ledger, target, frame)
            except (StorageError, OSError, ValueError) as exc:
                self.failed[key] = type(exc).__name__
        self.draft = next(iter(self.drafts.values()), None)
        self.jobs = {}
        self.deadline = None
        self.waiters = 0
        self.changed = asyncio.Event()

    async def start(self):
        data = await asyncio.to_thread(self.ledger.read)
        for task, rounds in data.get("tasks", {}).items():
            if rounds[-1]["status"] in ACTIVE:
                self.schedule(task, rounds[-1]["run_id"])

    def schedule(self, task, key):
        if key not in self.jobs:
            self.jobs[key] = asyncio.create_task(
                self.work(task, key), context=contextvars.Context()
            )

    async def close(self):
        for job in self.jobs.values():
            job.cancel()
        await asyncio.gather(*self.jobs.values(), return_exceptions=True)

    def latest(self, task, key):
        item = self.ledger.read()["tasks"][task][-1]
        if item["run_id"] != key or item["status"] not in ACTIVE:
            raise LostLeaseError
        return item

    def begin(self, task, key):
        with self.ledger.change() as (data, parent):
            rounds = data["tasks"][task]
            item = rounds[-1]
            if item["run_id"] != key or item["status"] not in ACTIVE:
                raise LostLeaseError
            item["status"] = "running"
            ids = item.get("book_ids", [self.run.book_id])
            item.setdefault("frames", {k: len(self.drafts[k].frames) - 1 for k in ids})
            item["snapshots"] = {
                k: self.drafts[k].frames[index].version
                for k, index in item["frames"].items()
            }
            item["snapshot"] = item["snapshots"][ids[0]]
            item["model_id"] = self.selection.subagent.id
            history = []
            for old in rounds[:-1]:
                history.extend(
                    [
                        HumanMessage(
                            content=old["goal"] + "\n" + "\n".join(old["messages"])
                        ),
                        AIMessage(content=old.get("summary") or old["status"]),
                    ]
                )
            return item, history

    def finish(self, task, key, state, summary, calls):
        from ..agent.review import Decision

        try:
            result = Decision.model_validate_json(summary)
            summary = result.summary
            declarations = [d.model_dump() for d in result.coverage]
        except ValueError:
            declarations = []
        with self.ledger.change() as (data, parent):
            item = data["tasks"][task][-1]
            if item["run_id"] != key or item["status"] != "running":
                raise LostLeaseError
            if state.context.seen < len(item["messages"]):
                return False
            item.update(
                status="completed",
                summary=summary[:1600],
                coverage=declarations,
                calls=calls,
                compression_calls=[
                    c.model_dump(mode="json") for c in state.context.calls
                ],
                events=[e.model_dump() for e in state.events],
            )
            for ticket, batch in state.proposals.items():
                data["proposals"][ticket] = dict(
                    task_id=task,
                    run_id=key,
                    frame=item["frames"][state.owners[ticket]],
                    book_id=state.owners[ticket],
                    seen=item["seen"],
                    batch=batch.model_dump(),
                    states=["pending"] * len(batch.changes),
                )
                item["proposals"].append(ticket)
            data["notice"] += 1
            item["notice"] = data["notice"]
            return True

    def fail(self, task, key, error, details=None):
        with self.ledger.change() as (data, parent):
            item = data["tasks"][task][-1]
            if item["run_id"] == key and item["status"] in ACTIVE:
                item.update(status="failed", error=error, **(details or {}))
                data["notice"] += 1
                item["notice"] = data["notice"]

    async def work(self, task, key):
        slots = self.scheduler.children
        try:
            while True:
                cap = await asyncio.to_thread(limit, self.scheduler.store)
                if not cap:
                    await asyncio.to_thread(self.fail, task, key, "delegation_disabled")
                    return
                if len(slots) < cap:
                    slots.add(key)
                    break
                await asyncio.sleep(0.15)
            item, history = await asyncio.to_thread(self.begin, task, key)
            await perform(self, task, item, history)
        except LostLeaseError:
            pass
        except Exception as exc:
            with suppress(LostLeaseError):
                await asyncio.to_thread(self.fail, task, key, type(exc).__name__)
        finally:
            slots.discard(key)
            self.changed.set()

    async def command(self, op, action, seen, **params):
        result = await asyncio.to_thread(
            self.ledger.command, op, action, seen, **params
        )
        if result["ok"]:
            key = result["run_id"]
            if result["status"] in ACTIVE:
                self.schedule(result["task_id"], key)
            elif result["status"] == "cancelled" and key in self.jobs:
                self.jobs[key].cancel()
                self.changed.set()
        return result

    def bind(self, op, tasks):
        with self.ledger.change() as (team, parent):
            if not tasks or not set(tasks) <= team["tasks"].keys():
                return None
            return team["waits"].setdefault(
                op, {k: team["tasks"][k][-1]["run_id"] for k in tasks}
            )

    async def wait(self, op, tasks, seen):
        # Waiting does not spend the parent deadline, including parallel wait calls.
        if not self.waiters and self.deadline:
            self.remaining = self.deadline.when() - asyncio.get_running_loop().time()
            self.deadline.reschedule(None)
        self.waiters += 1
        try:
            return await self.wait_bound(op, tasks, seen)
        finally:
            self.waiters -= 1
            if not self.waiters and self.deadline and not self.deadline.expired():
                with suppress(RuntimeError):
                    self.deadline.reschedule(
                        asyncio.get_running_loop().time() + self.remaining
                    )

    async def wait_bound(self, op, tasks, seen):
        targets = await asyncio.to_thread(self.bind, op, tasks)
        if not targets:
            return failure("unknown_task")
        while True:
            self.changed.clear()
            data = await asyncio.to_thread(self.ledger.read)
            ready = []
            waiting = []
            for task, key in targets.items():
                item = next(r for r in data["tasks"][task] if r["run_id"] == key)
                if item["status"] in ACTIVE:
                    waiting.append(task)
                else:
                    ready.append(
                        dict(
                            task_id=task,
                            **{
                                k: item[k]
                                for k in (
                                    "run_id",
                                    "status",
                                    "summary",
                                    "error",
                                    "proposals",
                                    "snapshot",
                                )
                                if k in item
                            },
                        )
                    )
            if ready:
                return dict(ok=True, reason="ready", ready=ready, waiting=waiting)
            instructions = await asyncio.to_thread(
                self.scheduler.store.inbox.before_model, self.run
            )
            if len(instructions) > seen:
                return dict(ok=True, reason="user", ready=[], waiting=waiting)
            with suppress(TimeoutError):
                await asyncio.wait_for(self.changed.wait(), 0.5)

    async def settle(self, state):
        data = await asyncio.to_thread(self.ledger.read)
        active = [
            key
            for key, rounds in data.get("tasks", {}).items()
            if rounds[-1]["status"] in ACTIVE
        ]
        if active:
            await self.wait(
                "finish-" + str(state.context.notice), active, state.context.seen
            )
            return False
        return data.get("notice", 0) == state.context.notice

    def report(self, seen):
        data = self.ledger.read()
        view = compact(data)
        for row in view["tasks"]:
            latest = data["tasks"][row["task_id"]][-1]
            if latest.get("notice", 0) <= seen and "summary" in row:
                row["summary"] = row["summary"][:160]
        view["draft"] = [
            {
                "proposal_id": r["proposal_id"],
                "instruction_seq": r["seen"],
                "paths": r["paths"],
            }
            for r in data.get("draft", [])
        ]
        return data.get("notice", 0), view
