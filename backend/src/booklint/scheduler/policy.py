"""Model-facing context policy for a single scheduler run."""

import asyncio
import json
from contextlib import asynccontextmanager
from functools import partial

from langchain.agents.middleware import (
    SummarizationMiddleware,
    wrap_model_call,
    wrap_tool_call,
)
from langchain_core.messages import AIMessage, HumanMessage, get_buffer_string
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.runnables import RunnableLambda

from ..agent.context import (
    SUMMARY_PROMPT,
    dump,
    visible_skills,
    working_messages,
)
from ..agent.prompts import GUIDANCE, MODES, REVIEW_RULES
from ..agent.review import Event, active_operation, checked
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


# Use the same conservative estimate for Chinese text in history and summary input.
count_history = partial(count_tokens_approximately, chars_per_token=1.5)


def summary_input(messages, window):
    # Native start_on="human" trimming can drop an entire long tool turn.
    material = get_buffer_string(messages, format="xml")
    budget = window * 3 // 4
    tokens = count_history([HumanMessage(content=material)])
    if tokens <= budget:
        return material
    side = len(material) * budget // (2 * tokens)
    return (
        material[:side]
        + "\n[中间材料超出摘要窗口，已省略，必要时重新核实]\n"
        + material[-side:]
    )


def summarization(scheduler, model, spec, compression, verify, *args):
    compressor = None

    async def generate(messages):
        nonlocal compressor
        if compressor is None:
            compressor = await asyncio.to_thread(scheduler.model_factory, compression)
        async with model_slot(scheduler, compression, verify, *args):
            async with asyncio.timeout(compression.request_timeout_seconds):
                response = await compressor.ainvoke(
                    [
                        ("system", SUMMARY_PROMPT),
                        ("human", summary_input(messages, compression.context_window)),
                    ],
                    config={"tags": ["compression"]},
                )
        if not response.text.strip():
            raise ValueError("压缩模型未返回摘要")
        return response.text

    # Leave headroom for tool schemas, runtime state and the response.
    limit = min(spec.context_window * 3 // 5, compression.context_window * 2 // 3)
    return SummarizationMiddleware(
        model=model,
        trigger=("tokens", limit),
        keep=("tokens", limit // 4),
        token_counter=count_history,
        trim_tokens_to_summarize=None,
        summarizer=RunnableLambda(generate),
    )


def context_policy(scheduler, run, state, selection, prompt):
    context = state.context

    @wrap_model_call
    async def prepare_context(request, handler):
        context.guard.check()
        # Inject host facts separately from untrusted tool text.
        facts = dict(
            book_id=run.book_id if len(run.book_ids) == 1 else None,
            books={
                k: {"version": d.live.version} for k, d in state.team.drafts.items()
            },
            unavailable=state.team.failed,
            already_processed=list(state.team.deliveries),
            checked_books=[
                k
                for k, d in state.team.drafts.items()
                if checked(state.events, k, d.versions)
            ],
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
        notice, report = await asyncio.to_thread(state.team.report, context.notice)
        material = dict(
            source="task_data",
            titles={k: d.base.record.title[:256] for k, d in state.team.drafts.items()},
            plan=context.plan,
            coverage_feedback=context.feedback,
        )
        context_note = [AIMessage(content=dump(material))]
        # wait_agent already returned these diffs in the current tool messages.
        for message in reversed(request.messages):
            if message.type != "tool":
                break
            if message.name == "wait_agent":
                for row in report["tasks"]:
                    if row["run_id"] in message.text:
                        row.pop("diffs", None)
        if report["tasks"] or report["pending"]:
            child_note = [
                AIMessage(content=dump({"source": "child_reports", **report}))
            ]
            context_note.extend(child_note)
        inbox = scheduler.store.inbox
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
            messages = working_messages(request.messages, prompt)
            context.visible = set(visible_skills(messages))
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

    return prepare_context


def task_audit(state, tools, store, run):
    names = {item.name for item in tools}

    @wrap_tool_call
    async def audit(request, handler):
        name = request.tool_call["name"]
        await asyncio.to_thread(store.inbox.emit, run, "tool_start", {"name": name})
        token = active_operation.set(
            json.dumps([request.state["messages"][-1].id, request.tool_call["id"]])
        )
        try:
            result = await handler(request)
        finally:
            active_operation.reset(token)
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
