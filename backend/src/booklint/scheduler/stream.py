"""Stream only the public summary field, never raw model JSON or reasoning."""

import asyncio
from json import JSONDecodeError

from langchain_core.messages import AIMessageChunk
from langchain_core.utils.json import parse_partial_json

MIN_CHARS = 24


async def stream_graph(graph, inputs, config, saver):
    from .usage import ModelCalls

    config = {
        **config,
        "callbacks": [*config["callbacks"], ModelCalls(saver.state.team)],
    }
    result = None
    text = ""
    previous = ""
    message_id = None
    async for kind, event in graph.astream(
        inputs, config=config, durability="sync", stream_mode=["values", "messages"]
    ):
        if kind == "values":
            result = event
            continue
        chunk, metadata = event
        if (
            not isinstance(chunk, AIMessageChunk)
            or metadata.get("langgraph_node") != "model"
            or "compression" in metadata.get("tags", [])
        ):
            continue
        if message_id != chunk.id:
            message_id = chunk.id
            text = ""
            previous = ""
        text += chunk.text
        if not text.lstrip().startswith("{"):
            continue
        try:
            data = parse_partial_json(text)
        except JSONDecodeError:
            continue
        summary = data.get("summary") if isinstance(data, dict) else None
        if (
            not isinstance(summary, str)
            or len(summary) - len(previous) < MIN_CHARS
            or not summary.startswith(previous)
        ):
            continue
        await asyncio.to_thread(
            saver.store.inbox.emit,
            saver.run,
            "text_delta",
            dict(id=message_id, offset=len(previous), delta=summary[len(previous) :]),
        )
        previous = summary
    if result is None:
        checkpoint = await saver.aget_tuple(config)
        result = checkpoint.checkpoint["channel_values"]
    # A nonblocking question can outlive the last tool. Park before validating
    # the answer; the publication transaction repeats this check under lock.
    await asyncio.to_thread(
        saver.store.inbox.after_graph, saver.run, saver.state.context.seen
    )
    if saver.state.team and not await saver.state.team.settle(saver.state):
        from .inbox import SuspendedError

        await asyncio.to_thread(saver.store.inbox.reconsider, saver.run)
        raise SuspendedError
    if not saver.state.context.feedback:
        from .report import feedback

        gaps = await asyncio.to_thread(
            feedback, saver.state, result["messages"][-1].text
        )
        if gaps:
            saver.state.context.feedback = gaps
            return await stream_graph(graph, {"messages": []}, config, saver)
    return result
