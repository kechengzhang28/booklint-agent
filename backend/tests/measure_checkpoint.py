"""Opt-in offline measurement. Run with pytest -s on a disposable database."""

import asyncio
import json
from time import perf_counter

import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_review import Script, edit
from test_scheduler import job as job

from booklint.agent.review import Review
from booklint.scheduler.checkpoint import RunSaver
from booklint.tools.revisions import BookContext


@pytest.mark.parametrize(("turns", "previews"), [(0, 1), (3, 12)])
def test_checkpoint_size(job, monkeypatch, turns, previews):
    scheduler, book = job
    store = scheduler.store
    session = store.create("measure")
    for _ in range(turns):
        key = store.submit(session, book.book_id, "校对" * 2000, "report", "script")
        with store.cursor() as cur:
            cur.execute(
                """UPDATE agent_runs SET status='completed',result='{"decision":{"summary":"完成"}}' WHERE id=%s""",
                (key,),
            )
    key = store.submit(session, book.book_id, "检查", "report", "script")
    run = store.claim()
    sizes = []
    save = store.save

    def record(active, snapshot):
        save(active, snapshot)
        sizes.append(
            len(
                json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode()
            )
        )

    monkeypatch.setattr(store, "save", record)
    step = 0

    def generate(self, messages, *args, **kwargs):
        nonlocal step
        from booklint.agent.context import SUMMARY_PROMPT

        if messages[0].text == SUMMARY_PROMPT:
            return ChatResult(
                generations=[ChatGeneration(message=AIMessage(content="校对"))]
            )
        step += 1
        if step <= previews:
            params = edit(self.version)
            params["changes"][0]["replacement"] = "改" + str(step)
            answer = AIMessage(
                content="",
                tool_calls=[dict(name="preview_text", args=params, id=str(step))],
            )
        else:
            answer = AIMessage(content='{"summary":"完成"}')
        return ChatResult(generations=[ChatGeneration(message=answer)])

    monkeypatch.setattr(Script, "_generate", generate)

    def interrupt(*args):
        raise RuntimeError("stop before publish")

    monkeypatch.setattr(scheduler, "publish", interrupt)
    with pytest.raises(RuntimeError, match="stop before publish"):
        asyncio.run(scheduler.execute(run))
    with store.cursor() as cur:
        cur.execute("UPDATE agent_runs SET expires=now() WHERE id=%s", (key,))
    ctx = BookContext(scheduler.space, store.tenant, book.book_id)
    start = perf_counter()
    resumed = store.claim()
    state = Review(ctx, book.current_version)
    saver = RunSaver(store, resumed, state)
    checkpoint = asyncio.run(saver.aget_tuple({}))
    elapsed = round((perf_counter() - start) * 1000, 2)
    assert checkpoint and len(state.proposals) == previews
    print(
        json.dumps(
            dict(
                turns=turns,
                previews=previews,
                writes=len(sizes),
                peak_bytes=max(sizes),
                total_bytes=sum(sizes),
                restore_ms=elapsed,
            )
        )
    )
