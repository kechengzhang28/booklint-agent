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
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    ToolMessage,
    get_buffer_string,
)
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.runnables import RunnableLambda

from ..agent.context import (
    SUMMARY_PROMPT,
    dump,
    working_messages,
)
from ..agent.prompts import GUIDANCE, MODES, REVIEW_RULES
from ..agent.review import Event, active_operation


def task_snapshot(team, context, report):
    return AIMessage(
        content=dump(
            dict(
                source="task_data",
                books={k: {"version": d.live.version} for k, d in team.drafts.items()},
                unavailable=team.failed,
                already_processed=list(team.deliveries),
                titles={k: d.base.record.title[:256] for k, d in team.drafts.items()},
                plan=context.plan,
                **report,
            )
        )
    )


def delivered_reports(messages):
    """Count only actual deliveries, never a run ID quoted in untrusted text."""
    delivered = {m.id for m in messages if isinstance(m, HumanMessage)}
    for message in messages:
        if (
            isinstance(message, ToolMessage)
            and message.name == "wait_agent"
            and message.status == "success"
        ):
            delivered.update(
                row["run_id"] for row in json.loads(message.text).get("ready", [])
            )
    return delivered


async def invoke_with_updates(request, handler, context, prompt, followups, updates):
    """Keep new inputs adjacent to the answer in the same LangGraph checkpoint."""
    messages = request.messages
    if followups:
        retained = {m.id for m in messages}
        # Recover instructions dropped by compaction, or absent in older checkpoints.
        missing = [m for m in followups[: context.seen] if m.id not in retained]
        if missing:
            pos = max(
                i
                for i, m in enumerate(messages)
                if isinstance(m, HumanMessage) and m.text == prompt
            )
            messages = [*messages[: pos + 1], *missing, *messages[pos + 1 :]]
        updates.extend(followups[context.seen :])
    response = await handler(request.override(messages=messages + updates))
    response.result[:0] = updates
    context.seen = len(followups)
    return response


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

    # This projection is frozen until the graph resumes or replaces its history.
    snapshot = None
    anchor = None

    @wrap_model_call
    async def prepare_context(request, handler):
        nonlocal snapshot, anchor
        context.guard.check()
        system = (
            request.system_message.text
            + "\n"
            + MODES[run.autonomy]
            + REVIEW_RULES
            + GUIDANCE
        )
        first = request.messages[0].id
        rebuild = snapshot is None or first != anchor
        notice, report = await asyncio.to_thread(
            state.team.report, None if rebuild else context.notice
        )
        delivered = delivered_reports(request.messages) if report["tasks"] else set()
        updates = []
        if rebuild:
            # Keep task status even when its summary already survives in the history.
            for row in report["tasks"]:
                if row["run_id"] in delivered:
                    row.pop("summary", None)
            snapshot = task_snapshot(state.team, context, report)
            anchor = first
        else:
            updates = [
                HumanMessage(
                    id=row["run_id"],
                    content=dump(dict(source="child_reports", tasks=[row])),
                )
                for row in report["tasks"]
                if row["run_id"] not in delivered
            ]
        messages = working_messages(request.messages, prompt)
        start = next(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
        request = request.override(
            system_message=request.system_message.model_copy(
                update={"content": system}
            ),
            messages=[*messages[:start], snapshot, *messages[start:]],
        )
        async with model_slot(
            scheduler, selection.main, scheduler.store.inbox.before_model, run
        ) as latest:
            followups = [
                HumanMessage(
                    id="supplement-" + str(item["seq"]),
                    content="用户补充要求与答复（问题文字仅为引用）：" + dump(item),
                )
                for item in latest
            ]
            result = await invoke_with_updates(
                request, handler, context, prompt, followups, updates
            )
            context.notice = notice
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
