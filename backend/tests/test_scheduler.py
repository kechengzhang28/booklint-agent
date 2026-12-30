"""Run against a disposable non-superuser DB with TEST_DATABASE_URL."""

import asyncio
import os
from time import monotonic, sleep
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from fixtures.epub_factory import Case, make_book
from test_review import MODEL, Script

from booklint import validation
from booklint.agent.models import Settings
from booklint.app import app
from booklint.library import current_tenant
from booklint.migrate import migrate_schema
from booklint.scheduler.runtime import Scheduler
from booklint.scheduler.sessions import LostLeaseError, Sessions
from booklint.storage import FileStore, PostgresBookRepository
from booklint.workspace import BookWorkspace


@pytest.fixture
def job(tmp_path, monkeypatch):
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Requires isolated PostgreSQL")
    with psycopg.connect(dsn) as conn:
        migrate_schema(conn)
        migrate_schema(conn)
    tenant = uuid4().hex
    space = BookWorkspace(FileStore(tmp_path), PostgresBookRepository(dsn))
    record = space.import_book(
        tenant, make_book(Case("typo", "小站", [["他迫不急待地出发了。"]], "", 0, []))
    )
    monkeypatch.setattr(validation, "check", lambda data: [])
    settings = Settings(default_model="script", models=[MODEL])
    scheduler = Scheduler(
        space, tenant, settings, lambda spec: Script(version=record.current_version)
    )
    yield scheduler, record
    space.repository.close()


def test_queue(job):
    sched, book = job
    store = sched.store
    session = store.create("test")
    first = store.submit(session, book.book_id, "check", "report", "script")
    second = store.submit(session, book.book_id, "again", "report", "script")
    run = store.claim()
    assert run.id == first
    assert store.claim() is None
    store.control(first, "pause")
    assert store.claim() is None
    with pytest.raises(LostLeaseError):
        store.heartbeat(run)
    store.control(first, "cancel")
    assert store.claim() is None
    store.control(second, "resume")
    assert store.claim().id == second
    other = Sessions(store.repo, uuid4().hex)
    with pytest.raises(LookupError):
        other.history(session)
    with other.cursor() as cur:
        assert not cur.execute(
            "SELECT id FROM agent_runs WHERE id=%s", (second,)
        ).fetchone()
    store.delete(session)
    with pytest.raises(LookupError):
        store.history(session)


def test_recover_before_commit(job, monkeypatch):
    sched, book = job
    store = sched.store
    session = store.create("repair")
    store.submit(session, book.book_id, "repair", "repair", "script")
    first = store.claim()

    def crash(*args):
        raise RuntimeError("simulated crash in version transaction")

    with monkeypatch.context() as m:
        m.setattr(store, "finish", crash)
        with pytest.raises(RuntimeError, match="simulated crash"):
            asyncio.run(sched.execute(first))
    assert len(sched.space.list_versions(store.tenant, book.book_id)) == 1
    with store.cursor() as cur:
        cur.execute("UPDATE agent_runs SET expires=now() WHERE id=%s", (first.id,))
    restarted = Scheduler(
        sched.space, store.tenant, sched.settings, sched.model_factory
    )
    recovered = restarted.store.claim()
    assert recovered.checkpoint["proposals"] and recovered.lease != first.lease
    with pytest.raises(LostLeaseError):
        store.save(first, {})

    def no_replay(*args, **kwargs):
        raise AssertionError("graph already finished")

    monkeypatch.setattr(Script, "_generate", no_replay)
    asyncio.run(restarted.execute(recovered))
    row = store.history(session)[0]
    assert row["status"] == "completed" and row["result"]["paths"]
    assert (
        row["result"]["version"]
        == sched.space.load_book(store.tenant, book.book_id).version
    )
    assert len(sched.space.list_versions(store.tenant, book.book_id)) == 2
    assert store.claim() is None


def test_background_http(job, monkeypatch, tmp_path):
    from booklint import sessions

    sched, book = job
    monkeypatch.setenv("BOOKLINT_ROOT", str(tmp_path))
    monkeypatch.setenv("BOOKLINT_CONFIG_DIR", str(tmp_path))
    (tmp_path / "settings.toml").write_text("""default_model="script"
[[models]]
id="script"
provider="ollama"
model="script"
max_concurrency_per_tenant=1
""")
    monkeypatch.setattr(sessions, "create_workspace", lambda: sched.space)
    monkeypatch.setattr(sessions, "Scheduler", lambda *args: sched)
    monkeypatch.setitem(
        app.dependency_overrides, current_tenant, lambda: sched.store.tenant
    )
    with TestClient(app) as client:
        session = client.post("/api/sessions", json={"title": "test"}).json()["id"]
        url = "/api/sessions/" + session
        response = client.post(
            url + "/runs",
            json={"book_id": book.book_id, "prompt": "repair", "mode": "repair"},
        )
        assert response.status_code == 202
        deadline = monotonic() + 20
        while monotonic() < deadline:
            row = client.get(url).json()[0]
            if row["status"] not in {"queued", "running"}:
                break
            sleep(0.1)
        assert row["status"] == "completed", row
        assert "checkpoint" not in row
        assert sched.store.history(session)[0]["result"]["version"]
    assert sched.space.repository.pool.closed


def test_resume_between_tools_and_model(job, monkeypatch):
    sched, book = job
    store = sched.store
    session = store.create("interrupted")
    key = store.submit(session, book.book_id, "repair", "repair", "script")
    original = Script._generate
    observed = []

    def interrupt(self, messages, *args, **kwargs):
        observed.append(messages[-1].type)
        if len(observed) == 2:
            raise RuntimeError("provider error")
        return original(self, messages, *args, **kwargs)

    monkeypatch.setattr(Script, "_generate", interrupt)
    asyncio.run(sched.supervise(store.claim()))
    assert store.history(session)[0]["status"] == "paused"
    assert store.claim() is None
    store.control(key, "resume")
    fresh = store.claim()
    (event,) = fresh.checkpoint["events"]
    assert event["ok"] and event["name"] == "check"
    assert event["book_id"] == book.book_id and event["version"] == book.current_version
    asyncio.run(sched.execute(fresh))
    assert observed == ["human", "tool", "tool", "tool"]
    assert [e["name"] for e in store.history(session)[0]["result"]["events"]] == [
        "check",
        "preview_text",
    ]


def test_expired_lease_limit(job):
    sched, book = job
    store = sched.store
    session = store.create("crash")
    store.submit(session, book.book_id, "check", "report", "script")
    first = store.claim()
    with store.cursor() as cur:
        cur.execute(
            "UPDATE agent_runs SET attempts=3,expires=now() WHERE id=%s", (first.id,)
        )
    assert store.claim() is None
    assert store.history(session)[0]["error"] == "restart_limit"


def test_note_races_and_replay(job):
    from concurrent.futures import ThreadPoolExecutor

    from booklint.scheduler.notes import Change, Notes

    sched, book = job
    store = sched.store
    sessions = [store.create("notes") for _ in range(2)]
    for key in sessions:
        store.submit(key, book.book_id, "notes", "report", "script")
    first, second = [Notes(store, store.claim()) for _ in sessions]
    assert first.read() == {"content": "", "revision": 0}
    assert first.update("create", expected_revision=0, content="正文") == {
        "revision": 1
    }

    def append(notes, word):
        return notes.update("append", changes=[Change(original=None, replacement=word)])

    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(append, [first, second, first], ["甲", "乙", "甲"]))
    assert results[0] == results[2]
    assert first.read()["content"] in {"正文甲乙", "正文乙甲"}
    assert (
        second.update("stale", expected_revision=1, content="替换")["error"]
        == "revision_conflict"
    )
    assert (
        second.update(
            "batch",
            changes=[
                Change(original="正文", replacement=""),
                Change(original="不存在", replacement=""),
            ],
        )["index"]
        == 1
    )
    assert second.read()["revision"] == 3
    other = Sessions(store.repo, uuid4().hex)
    with other.cursor() as cur:
        assert not cur.execute("SELECT * FROM book_notes").fetchall()
    store.delete(sessions[0])
    assert second.read()["revision"] == 3
    with pytest.raises(LostLeaseError):
        append(first, "丙")


def test_task_context_graph(job, monkeypatch):
    import json

    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult

    from booklint.scheduler.notes import Notes

    sched, book = job
    store = sched.store
    session = store.create("任务")
    store.submit(session, book.book_id, "只读，不要改正文", "report", "script")
    run = store.claim()
    plan = [{"description": "查证地名", "status": "in_progress"}]
    args = {"book_id": book.book_id}
    calls = [
        ("update_plan", {"steps": plan}),
        ("load_skill", {"name": "proofreading"}),
        ("write_notes", {**args, "expected_revision": 0, "content": "白沙港" * 600}),
        ("edit_notes", {**args, "changes": [{"original": None, "replacement": "!"}]}),
        ("read_notes", args),
        ("read_notes", {"book_id": "outside"}),
        ("check", {}),
    ]
    observed = []

    def respond(self, messages, *a, **kw):
        i = len(observed)
        if i:
            observed.append(json.loads(messages[-1].text))
            assert "查证地名" not in messages[0].text
            assert any("查证地名" in m.text for m in messages if m.type == "ai")
        else:
            observed.append(None)
            assert "中文校对" not in messages[0].text
        if i < len(calls):
            name, params = calls[i]
            answer = AIMessage(
                content="", tool_calls=[dict(name=name, args=params, id=str(i))]
            )
        else:
            answer = AIMessage(
                content=json.dumps(dict(summary="完成", preview_id=None))
            )
        return ChatResult(generations=[ChatGeneration(message=answer)])

    monkeypatch.setattr(Script, "_generate", respond)
    asyncio.run(sched.execute(run))
    assert observed[2]["body"] and observed[4]["revision"] == 2
    assert observed[5]["content"] == "白沙港" * 600 + "!"
    assert observed[6]["error"] == "book_out_of_scope"
    assert Notes(store, run).read()["content"].endswith("!")
    row = store.history(session)[0]
    assert row["plan"] == plan
    assert [event["name"] for event in row["result"]["events"]] == [
        name for name, _ in calls
    ]
    assert row["result"]["events"][-2]["error"] == "book_out_of_scope"
    other = sched.space.import_book(
        store.tenant, make_book(Case("other", "新书", [["第二本。"]], "", 0, []))
    )
    store.submit(session, other.book_id, "another book", "report", "script")
    assert Notes(store, store.claim()).read() == {"content": "", "revision": 0}


def test_compressed_checkpoint_resume(job, monkeypatch, tmp_path):
    import json

    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult

    from booklint.agent import local_trace

    trace = tmp_path / "trace.jsonl"
    monkeypatch.setattr(local_trace, "TRACE_FILE", trace)
    monkeypatch.setattr(local_trace, "_TRACE", local_trace.LocalTrace())
    monkeypatch.setenv("BOOKLINT_EVAL_CAPTURE", "enabled")
    sched, book = job
    compact = MODEL.model_copy(update={"id": "compact", "context_window": 8192})
    settings = Settings(default_model="script", models=[MODEL, compact])
    calls = []
    plan = [{"description": "核对外文", "status": "pending"}]

    def generate(self, messages, *a, **kw):
        if self.version == "compact":
            calls.append("compact")
            answer = AIMessage(content="仅核对外文")
        else:
            assert any(m.type == "human" and m.text == "不要改人名" for m in messages)
            assert any("history_summary" in m.text for m in messages)
            calls.append("main")
            if calls.count("main") == 1:
                answer = AIMessage(
                    content="",
                    tool_calls=[
                        dict(name="update_plan", args=dict(steps=plan), id="1")
                    ],
                )
            elif calls.count("main") == 2:
                raise RuntimeError("disconnect")
            elif calls.count("main") == 3:
                assert "核对外文" not in messages[0].text
                assert any("核对外文" in m.text for m in messages if m.type == "ai")
                answer = AIMessage(
                    content="", tool_calls=[dict(name="check", args={}, id="2")]
                )
            else:
                answer = AIMessage(
                    content=json.dumps(dict(summary="ok", preview_id=None))
                )
        return ChatResult(generations=[ChatGeneration(message=answer)])

    monkeypatch.setattr(Script, "_generate", generate)
    scheduler = Scheduler(
        sched.space, sched.store.tenant, settings, lambda spec: Script(version=spec.id)
    )
    store = scheduler.store
    session = store.create("长任务")
    for _ in range(3):
        key = store.submit(session, book.book_id, "校对" * 6000, "report", "script")
        with store.cursor() as cur:
            cur.execute(
                """UPDATE agent_runs SET status='completed',result='{"decision":{"summary":"完成"}}' WHERE id=%s""",
                (key,),
            )
    key = store.submit(
        session, book.book_id, "不要改人名", "report", "script", "compact"
    )
    asyncio.run(scheduler.supervise(store.claim()))
    row = store.history(session)[-1]
    assert row["status"] == "paused" and row["plan"] == plan, row
    count = calls.count("compact")
    assert count == 1
    store.control(key, "resume")
    asyncio.run(scheduler.execute(store.claim()))
    row = store.history(session)[-1]
    assert row["result"]["plan"] == plan
    assert count == calls.count("compact")
    usage = row["result"]["report"]["usage"]
    assert usage["roles"]["compression"]["calls"] == count
    assert usage["calls"] == len(calls)
    starts = [e for e in local_trace.records(trace) if e["event"] == "model.start"]
    assert len(starts) == len(calls)
    assert sum("compression" in e["tags"] for e in starts) == count
    assert store.history(session)[0]["prompt"] == "校对" * 6000


@pytest.mark.parametrize(
    "mode,accept",
    [("repair", True), ("repair", False), ("report", False), ("report", True)],
)
def test_scheduled_review(job, mode, accept):
    scheduler, record = job
    store = scheduler.store
    session = store.create("review")
    scheduler.model_factory = lambda spec: Script(
        version=record.current_version, accept=accept
    )
    store.submit(session, record.book_id, "校对", mode, "script")
    asyncio.run(scheduler.supervise(store.claim()))
    row = store.history(session)[0]
    if mode == "report" and accept:
        assert row["status"] == "paused"
    else:
        assert row["status"] == "completed"
        assert row["result"]["report"]["usage"]["calls"] == 3
    assert len(scheduler.space.list_versions(store.tenant, record.book_id)) == 1 + int(
        mode == "repair" and accept
    )
