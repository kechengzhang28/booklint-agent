"""Stream public Markdown text from the parent model only."""

import asyncio
from uuid import uuid4

from langchain_core.messages import AIMessageChunk

MIN_CHARS = 24


async def stream_graph(graph, inputs, config, saver):
    from .usage import ModelCalls

    config = {
        **config,
        "callbacks": [*config["callbacks"], ModelCalls(saver.state.team)],
    }
    result = None
    offset = 0
    buffer = ""
    message_id = None

    async def flush():
        nonlocal offset, buffer
        if buffer:
            await asyncio.to_thread(
                saver.store.inbox.emit,
                saver.run,
                "text_delta",
                dict(id=message_id, offset=offset, delta=buffer),
            )
            offset += len(buffer)
            buffer = ""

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
        if chunk.tool_call_chunks or chunk.tool_calls:
            buffer = ""
            continue
        if not chunk.text:
            continue
        if message_id is None or (chunk.id and message_id != chunk.id):
            message_id = chunk.id or uuid4().hex
            offset = 0
            buffer = ""
        buffer += chunk.text
        if offset == 0 or len(buffer) >= MIN_CHARS:
            await flush()
    await flush()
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
    return result
