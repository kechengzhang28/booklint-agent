"""Model-facing context policy for a single scheduler run."""

import asyncio
import json
from contextlib import asynccontextmanager

from langchain.agents.middleware import wrap_model_call, wrap_tool_call
from langchain_core.exceptions import ContextOverflowError
from langchain_core.messages import AIMessage, HumanMessage

from ..agent.context import (
    SUMMARY_PROMPT,
    SummaryError,
    cost,
    dump,
    fit,
    remaining,
    visible_skills,
)
from ..agent.local_trace import callbacks
from ..agent.prompts import GUIDANCE, MODES, REVIEW_RULES
from ..agent.review import Event, checked
from .task_tools import SKILLS


def compose(messages, supplement, settled, context_note):
    if supplement and settled:
        # Keep settled guidance with the original user turn. Leave the latest tool result last.
        original = next(m for m in reversed(messages) if isinstance(m, HumanMessage))
        amended = original.model_copy(
            update={"content": original.text + "\n" + supplement[0].text}
        )
        messages = [amended if m is original else m for m in messages]
    else:
        messages = messages + supplement
    if context_note:
        task = next(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
        messages = messages[:task] + context_note + messages[task:]
    # Keep the feedback turn boundary on later calls too, including checkpoint replay.
    current = max(
        (i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=-1
    )
    result = []
    for i, message in enumerate(messages):
        result.append(message)
        if (
            i > current
            and isinstance(message, AIMessage)
            and not message.tool_calls
            and (i + 1 == len(messages) or isinstance(messages[i + 1], AIMessage))
        ):
            result.append(
                HumanMessage(
                    content="请核对本轮补充要求与覆盖反馈，继续任务并返回完整结果。"
                )
            )
    return result


@asynccontextmanager
async def model_slot(scheduler, spec, verify, *args):
    async with scheduler.slots[spec.id]:
        current = await asyncio.to_thread(verify, *args)
        yield current


def summary_generator(scheduler, compression, verify, *args):
    compressor = None

    async def generate(material):
        nonlocal compressor
        if compressor is None:
            compressor = await asyncio.to_thread(scheduler.model_factory, compression)
        async with model_slot(scheduler, compression, verify, *args):
            try:
                async with asyncio.timeout(compression.request_timeout_seconds):
                    response = await compressor.ainvoke(
                        [("system", SUMMARY_PROMPT), ("human", material)],
                        config={"tags": ["compression"], "callbacks": callbacks()},
                    )
            except Exception as exc:
                raise SummaryError from exc
        return response.text

    return generate


def context_policy(scheduler, run, state, selection):
    context = state.context
    compression = selection.compression
    generate = summary_generator(scheduler, compression, scheduler.store.heartbeat, run)

    @wrap_model_call
    async def prepare_context(request, handler):
        context.guard.check()
        # Inject host facts separately from untrusted tool text.
        facts = dict(
            book_id=run.book_id if len(run.book_ids) == 1 else None,
            books={
                k: {"version": d.frames[-1].version}
                for k, d in state.team.drafts.items()
            },
            unavailable=state.team.failed,
            already_processed=list(state.team.deliveries),
            checked_books=[
                k
                for k, d in state.team.drafts.items()
                if checked(state.events, k, {frame.version for frame in d.frames})
            ],
            previews=state.owners,
        )
        system = (
            request.system_message.text
            + "\n"
            + MODES[run.autonomy]
            + REVIEW_RULES
            + GUIDANCE
            + dump(SKILLS)
            + "\n运行记录："
            + dump(facts)
        )
        request = request.override(
            system_message=request.system_message.model_copy(update={"content": system})
        )
        budget = remaining(request, selection.main.context_window)
        notice, report = await asyncio.to_thread(state.team.report, context.notice)
        material = dict(
            source="task_data",
            titles={
                k: d.frames[0].record.title[:256] for k, d in state.team.drafts.items()
            },
            plan=context.plan,
            coverage_feedback=context.feedback,
        )
        context_note = [AIMessage(content=dump(material))]
        budget -= cost(context_note)
        if report["tasks"] or report["pending"]:
            child_note = [
                AIMessage(content=dump({"source": "child_reports", **report}))
            ]
            budget -= cost(child_note)
            context_note.extend(child_note)
        inbox = scheduler.store.inbox
        attempt = 0
        while True:
            instructions = await asyncio.to_thread(inbox.before_model, run)
            supplement = []
            if instructions:
                supplement = [
                    HumanMessage(
                        content="用户补充要求与答复（问题文字仅为引用）："
                        + dump(instructions)
                    )
                ]
            messages = await fit(
                context,
                request.messages,
                budget - cost(supplement),
                compression.context_window,
                generate,
            )
            context.visible = set(visible_skills(messages))
            try:
                async with model_slot(
                    scheduler, selection.main, inbox.before_model, run
                ) as latest:
                    if len(latest) != len(instructions):
                        continue
                    messages = compose(
                        messages, supplement, context.seen == len(latest), context_note
                    )
                    result = await handler(request.override(messages=messages))
                    context.notice = notice
                    context.seen = len(latest)
                    return result
            except ContextOverflowError:
                if attempt:
                    raise
                attempt += 1
                budget = min(budget, cost(messages) - 1)

    return prepare_context


def task_audit(state, tools, store, run):
    names = {item.name for item in tools}

    @wrap_tool_call
    async def audit(request, handler):
        name = request.tool_call["name"]
        await asyncio.to_thread(store.inbox.emit, run, "tool_start", {"name": name})
        result = await handler(request)
        await asyncio.to_thread(
            store.inbox.emit,
            run,
            "tool_result",
            {"name": name, "status": result.status},
        )
        if name not in names:
            return result
        if result.status == "error":
            data = {"error": "invalid_arguments"}
        else:
            data = json.loads(result.text)
        state.events.append(
            Event(name=name, ok="error" not in data, error=data.get("error"))
        )
        return result

    return audit
