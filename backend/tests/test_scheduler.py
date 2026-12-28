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
    return scheduler, record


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
    monkeypatch.setattr(sessions, "workspace", lambda: sched.space)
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
    assert fresh.checkpoint["checked"]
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
