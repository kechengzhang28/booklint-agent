import asyncio
from types import SimpleNamespace

from langchain_core.messages import AIMessageChunk, ToolMessage
from test_scheduler import job as job
from test_team import fixture_team

from booklint.scheduler.findings import Finding, update
from booklint.scheduler.stream import stream_graph


def test_findings_replay_and_scope(job):
    team = fixture_team(job, "report")
    ledger = team.ledger
    key = job[1].book_id
    item = Finding(type="doubt", location="chapter 1", reason="ambiguous")
    result = update(ledger, "add", 0, key, [item])
    assert result["ids"] == ["f1"]
    assert update(ledger, "add", 0, key, [item]) == result
    assert update(ledger, "other", 0, "outside", [item])["error"] == "book_out_of_scope"
    assert update(ledger, "stale", 1, key, [item])["error"] == "stale_decision"
    assert (
        update(ledger, "bad", 0, key, [item, Finding(id="unknown", status="resolved")])[
            "index"
        ]
        == 1
    )
    assert len(team.report()[1]["findings"]) == 1
    assert "findings" not in team.report(0)[1]
    assert update(ledger, "edit", 0, key, [Finding(id="f1", reason="checked"), item])[
        "ids"
    ] == ["f1", "f2"]
    assert update(ledger, "resolve", 0, key, [Finding(id="f1", status="resolved")])[
        "ok"
    ]
    assert [f["id"] for f in team.report()[1]["findings"]] == ["f2"]
    assert ledger.read()["findings"]["f1"]["reason"] == "checked"
    from booklint.scheduler.ledger import Ledger

    restored = Ledger(team.scheduler.store, team.run)
    assert restored.read()["findings"] == ledger.read()["findings"]


def test_markdown_stream():
    events = []

    async def stream(*args, **kwargs):
        model = {"langgraph_node": "model"}
        yield (
            "messages",
            (AIMessageChunk(content="private"), dict(model, tags=["compression"])),
        )
        yield "messages", (ToolMessage(content="evidence", tool_call_id="t"), model)
        yield "messages", (AIMessageChunk(content="child"), {"langgraph_node": "child"})
        yield (
            "messages",
            (
                AIMessageChunk(
                    content="",
                    tool_call_chunks=[dict(name="read", args="{}", id="c", index=0)],
                ),
                model,
            ),
        )
        for part in ("## 📖", " **已完成**"):
            yield "messages", (AIMessageChunk(content=part, id="a"), model)
        yield "values", {"done": True}

    async def settle(state):
        return True

    inbox = SimpleNamespace(
        emit=lambda run, kind, payload: events.append(payload),
        after_graph=lambda *_: None,
    )
    store = SimpleNamespace(inbox=inbox)
    team = SimpleNamespace(
        run=SimpleNamespace(id="task"),
        scheduler=SimpleNamespace(store=store),
        selection=None,
        settle=settle,
    )
    saver = SimpleNamespace(
        store=store,
        run=team.run,
        state=SimpleNamespace(team=team, context=SimpleNamespace(seen=0)),
    )
    assert asyncio.run(
        stream_graph(SimpleNamespace(astream=stream), {}, {"callbacks": []}, saver)
    ) == {"done": True}
    assert events == [
        dict(id="a", offset=0, delta="## 📖"),
        dict(id="a", offset=4, delta=" **已完成**"),
    ]
