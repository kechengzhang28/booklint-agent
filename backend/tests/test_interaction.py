"""Durable user interactions against the real graph and isolated PostgreSQL."""

import asyncio
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_review import Script
from test_scheduler import job as job

from booklint.scheduler.runtime import Scheduler
from booklint.scheduler.sessions import Sessions
from booklint.sessions import event_stream


def answer(message):
    return ChatResult(generations=[ChatGeneration(message=message)])


def tool(name, **args):
    return AIMessage(content="", tool_calls=[dict(name=name, args=args, id=name)])


def done():
    return AIMessage(content="ok")


def test_wait_restart(job, monkeypatch):
    sched, book = job
    store = sched.store
    session = store.create("waiting")
    key = store.submit(
        session, [book.book_id], "检查全书", "report", "script", autonomy="writing"
    )
    seen = []

    def generate(self, messages, *args, **kwargs):
        seen.append(messages)
        if len(seen) == 1:
            return answer(
                tool("ask_user", question="是否保留繁体？", options=["是", "否"])
            )
        if len(seen) == 2:
            return answer(tool("check"))
        return answer(done())

    monkeypatch.setattr(Script, "_generate", generate)
    asyncio.run(sched.supervise(store.claim()))
    row = store.history(session)[0]
    assert row["status"] == "waiting", row
    q = row["questions"][0]["id"]
    assert store.claim() is None and len(seen) == 1
    restart = Scheduler(sched.space, store.tenant, sched.settings, sched.model_factory)
    store.control(key, "pause")
    msg = uuid4()
    for _ in range(2):
        assert store.inbox.send(key, msg, "保留繁体", q)["seq"] == 1
    with pytest.raises(LookupError):
        store.inbox.send(key, uuid4(), "改为简体", q)
    assert restart.store.claim() is None
    store.control(key, "resume")
    asyncio.run(restart.execute(restart.store.claim()))
    final = store.history(session)[0]
    assert final["status"] == "completed" and len(final["questions"]) == 1
    assert any("保留繁体" in m.text and m.type == "human" for m in seen[1])
    assert len(seen) == 3
    assert [m.text for m in seen[2][: len(seen[1])]] == [m.text for m in seen[1]]
    assert sum("保留繁体" in m.text for m in seen[2]) == 1


def test_late_instruction_blocks_publication(job, monkeypatch):
    sched, book = job
    store = sched.store
    session = store.create("race")
    key = store.submit(session, [book.book_id], "改错字", "repair", "script")
    run = store.claim()
    original = sched.publish

    def send_first(*args):
        store.inbox.send(key, uuid4(), "不要保存")
        original(*args)

    monkeypatch.setattr(sched, "publish", send_first)
    asyncio.run(sched.execute(run))
    assert len(sched.space.list_versions(store.tenant, book.book_id)) == 1
    assert store.history(session)[0]["status"] == "queued"
    monkeypatch.setattr(sched, "publish", original)
    seen = []

    def revise(self, messages, *a, **kw):
        seen.append(messages[-1].text)
        return answer(done())

    monkeypatch.setattr(Script, "_generate", revise)
    asyncio.run(sched.execute(store.claim()))
    assert len(seen) == 1 and "不要保存" in seen[0]
    assert store.history(session)[0]["status"] == "completed"
    with pytest.raises(LookupError):
        store.inbox.send(key, uuid4(), "already done")


def test_queue_delivery(job):
    sched, book = job
    store = sched.store
    session = store.create("queue")
    key = store.submit(session, [book.book_id], "first", "report", "script")
    run = store.claim()
    request_id = uuid4()

    def submit():
        return store.submit(
            session, [book.book_id], "next", "report", "script", request_id=request_id
        )

    queued = submit()
    assert submit() == queued
    store.inbox.queue(queued, text="提前发送")
    store.inbox.queue(queued, target=key)
    with pytest.raises(LookupError):
        store.inbox.queue(queued, target=key)
    assert store.inbox.before_model(run)[0]["text"] == "提前发送"
    assert store.history(session)[1]["status"] == "cancelled"
    question = store.inbox.ask(run, "same", "why", [], True)
    assert store.inbox.ask(run, "same", "why", [], True) == question
    store.inbox.send(key, uuid4(), "early", question)
    assert len(store.inbox.before_model(run)) == 2
    store.control(key, "cancel")
    assert store.claim() is None


def test_replay(job):
    sched, book = job
    store = sched.store
    session = store.create("events")
    store.submit(
        session, [book.book_id], "first", "repair", "script", autonomy="automatic"
    )
    cursor = store.snapshot(session)["cursor"]
    run = store.claim()
    with pytest.raises(LookupError):
        store.inbox.ask(run, "op", "test", [], False)
    asyncio.run(sched.execute(run))
    events = store.inbox.replay(session, cursor)
    assert [e["seq"] for e in events] == list(
        range(cursor + 1, store.snapshot(session)["cursor"] + 1)
    )
    assert {"tool_start", "tool_result", "status", "text", "usage"} <= {
        e["kind"] for e in events
    }
    assert store.inbox.replay(session, events[-1]["seq"]) == []
    other = Sessions(store.repo, uuid4().hex)
    with pytest.raises(LookupError):
        other.inbox.replay(session, 0)

    async def first():
        stream = event_stream(store, session, cursor, events)
        packet = await anext(stream)
        assert f"id: {cursor + 1}" in packet and str(run.id) in packet
        await stream.aclose()

    asyncio.run(first())
    with store.cursor() as cur:
        cur.execute(
            "DELETE FROM agent_events WHERE session_id=%s AND seq<=%s",
            (session, cursor + 1),
        )
    assert store.inbox.replay(session, cursor)[0]["kind"] == "reset"


def test_nonblocking_question(job, monkeypatch):
    sched, book = job
    store = sched.store
    session = store.create("deferred")
    key = store.submit(session, [book.book_id], "check", "report", "script")
    calls = iter(
        [
            tool("ask_user", question="全书如何处理？", wait=False),
            tool("check"),
            done(),
            done(),
        ]
    )
    monkeypatch.setattr(
        Script, "_generate", lambda *args, **kwargs: answer(next(calls))
    )
    asyncio.run(sched.supervise(store.claim()))
    row = store.history(session)[0]
    assert row["status"] == "waiting" and store.claim() is None
    store.inbox.send(key, uuid4(), "保留", row["questions"][0]["id"])
    asyncio.run(sched.execute(store.claim()))
    assert store.history(session)[0]["status"] == "completed"


def test_http_interaction(job):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from booklint.sessions import get_scheduler, router

    sched, book = job
    store = sched.store
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_scheduler] = lambda: sched
    session = store.create("api")
    url = f"/api/sessions/{session}"
    with TestClient(app) as client:
        data = dict(
            book_ids=[book.book_id],
            request_id=str(uuid4()),
            prompt="检查",
            autonomy="automatic",
        )
        old = dict(data, book_id=book.book_id)
        del old["book_ids"]
        assert client.post(url + "/runs", json=old).status_code == 422
        key = client.post(url + "/runs", json=data).json()["id"]
        assert client.post(url + "/runs", json=data).json()["id"] == key
        assert store.claim().autonomy == "automatic"
        snapshot = client.get(url + "/snapshot").json()
        assert len(snapshot["runs"]) == 1
        message = dict(message_id=str(uuid4()), text="保留标点")
        for _ in range(2):
            response = client.post(f"/api/sessions/runs/{key}/messages", json=message)
            assert response.json()["seq"] == 1
        data.update(request_id=str(uuid4()), prompt="next")
        queue = client.post(url + "/runs", json=data).json()["id"]
        assert client.patch(
            f"/api/sessions/queue/{queue}", json=dict(text="目录")
        ).is_success
        assert client.post(f"/api/sessions/queue/{queue}/steer/{key}").is_success
        result = client.get(url + "/events?after=0", headers={"Last-Event-ID": "99999"})
        assert "event: reset" in result.text and result.headers[
            "content-type"
        ].startswith("text/event-stream")
        assert client.get(f"/api/sessions/{uuid4()}/events").status_code == 404
        assert store.history(session)[0]["instructions"][-1]["text"] == "目录"
