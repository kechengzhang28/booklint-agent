"""Product API integration, always on the isolated PostgreSQL test database."""

import asyncio
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_multi import second
from test_scheduler import job as job

from booklint.library import current_tenant, router, workspace
from booklint.sessions import get_scheduler
from booklint.sessions import router as sessions
from booklint.shelf import router as shelf


def client(scheduler):
    app = FastAPI()
    for item in (router, sessions, shelf):
        app.include_router(item)
    app.dependency_overrides[workspace] = lambda: scheduler.space
    app.dependency_overrides[current_tenant] = lambda: scheduler.store.tenant
    app.dependency_overrides[get_scheduler] = lambda: scheduler
    return TestClient(app)


def test_library_actions(job):
    scheduler, book = job
    other = second(scheduler)
    store = scheduler.store
    key = store.create("review")
    ids = [book.book_id, other.book_id]
    task = store.submit(key, [book.book_id], "proof", "report", "script")
    with client(scheduler) as http:

        def action(name, keys):
            return http.post("/api/books/" + name, json={"book_ids": keys})

        assert action("delete", ids).status_code == 409
        assert action("delete", [other.book_id, "missing"]).status_code == 404
        assert len(http.get("/api/books").json()["items"]) == 2
        with ZipFile(BytesIO(action("export", ids).content)) as archive:
            assert len(archive.namelist()) == 2
        store.control(task, "cancel")
        assert action("delete", ids).json() == {"deleted": ids}
        assert http.get("/api/books").json()["items"] == []
        assert http.get("/api/books/" + ids[0] + "/versions").status_code == 404
        snapshot = store.snapshot(key)
        assert (
            snapshot["selected"] == [] and snapshot["runs"][0]["sent_books"] == ids[:1]
        )


def test_thread_settings(job):
    scheduler, book = job
    store = scheduler.store
    key = store.create("title")
    with client(scheduler) as http:
        url = "/api/sessions/" + str(key)
        assert http.patch(url, json={"pinned": True, "title": "new"}).json()["pinned"]
        assert (
            http.post(
                url + "/runs",
                json=dict(
                    book_ids=[book.book_id],
                    prompt="keyword",
                    preferences="use punctuation",
                    mode="repair",
                ),
            ).status_code
            == 202
        )
        assert http.get("/api/sessions?query=keyword").json()[0]["title"] == "new"
        run = store.claim()
        assert run.preferences == "use punctuation"
        asyncio.run(scheduler.execute(run))
        usage = http.get("/api/sessions/usage").json()[0]["usage"]
        assert usage["calls"] == usage["roles"]["main"]["calls"] == 3
        detail = http.get(f"/api/sessions/usage?session_id={key}").json()[0]
        assert detail["usage"] == usage
        assert any("check" in c["requested_tools"] for c in detail["model_calls"])


def test_declared_cover(job):
    scheduler, _ = job
    data = (
        Path(__file__).resolve().parents[2]
        / "cases/synthetic/001-lighthouse/original.epub"
    ).read_bytes()
    book = scheduler.space.import_book(scheduler.store.tenant, data)
    with client(scheduler) as http:
        cover = http.get("/api/books/" + book.book_id + "/cover")
        assert cover.headers["content-type"] == "image/png"
        assert cover.content.startswith(b"\x89PNG")


def test_interrupted_usage(job):
    from types import SimpleNamespace
    from uuid import uuid4

    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, LLMResult

    from booklint.scheduler.sessions import Sessions
    from booklint.scheduler.usage import ModelCalls

    scheduler, book = job
    store = scheduler.store
    session = store.create("interrupted")
    task = store.submit(session, [book.book_id], "check", "report", "script")
    team = SimpleNamespace(
        scheduler=scheduler,
        run=store.claim(),
        selection=scheduler.settings.resolve(main="script"),
    )
    parent = ModelCalls(team)
    child = ModelCalls(team, "child-1")
    first, second, third, fourth = [uuid4() for _ in range(4)]
    for handler, call, tags in [
        (parent, first, []),
        (child, second, []),
        (child, third, ["compression"]),
        (parent, fourth, []),
    ]:
        handler.on_chat_model_start({}, [], run_id=call, tags=tags)
    answer = AIMessage(
        content="private",
        usage_metadata={
            "input_tokens": 12,
            "output_tokens": 5,
            "total_tokens": 17,
            "input_token_details": {"cache_read": 3, "cache_creation": 0},
            "output_token_details": {"reasoning": 2},
        },
    )
    response = LLMResult(generations=[[ChatGeneration(message=answer)]])
    parent.on_llm_end(response, run_id=first)
    parent.on_llm_end(response, run_id=first)
    child.on_llm_error(RuntimeError(), run_id=second)
    child.on_llm_error(asyncio.CancelledError(), run_id=third)
    store.control(task, "cancel")
    with client(scheduler) as http:
        url = f"/api/sessions/usage?session_id={session}"
        row = http.get(url).json()[0]
        assert row["status"] == "cancelled"
        assert "private" not in str(row)
        calls = row["model_calls"]
        assert {c["status"] for c in calls} == {
            "completed",
            "started",
            "error",
            "cancelled",
        }
        assert "model_calls" not in http.get("/api/sessions/usage").json()[0]
        usage = row["usage"]
        assert usage["calls"] == 4 and usage["missing_calls"] == 3
        assert usage["input_tokens"] is None and usage["known_input_tokens"] == 12
        assert usage["known_output_tokens"] == 5
        assert set(usage["roles"]) == {"main", "subagent", "compression"}
        assert calls[0]["cache_read"] == 3 and calls[0]["reasoning"] == 2
        with Sessions(store.repo, uuid4().hex).cursor() as cur:
            assert not cur.execute(
                "SELECT 1 FROM agent_model_calls WHERE run_id=%s", (task,)
            ).fetchone()
        store.delete(session)
        assert http.get(url).json() == []
        with store.cursor() as cur:
            assert not cur.execute(
                "SELECT 1 FROM agent_model_calls WHERE run_id=%s", (task,)
            ).fetchone()


def test_delegation_preferences(job):
    scheduler, _ = job
    url = "/api/sessions/settings/delegation"
    with client(scheduler) as http:
        assert http.get(url).json()["max_children"] == 3
        for value in (0, 8, 3):
            assert http.put(url, json={"max_children": value}).status_code == 200
            assert http.get(url).json()["max_children"] == value
        for value in (-1, 9):
            assert http.put(url, json={"max_children": value}).status_code == 422
        assert http.get(url).json()["max_children"] == 3


def test_delete_preserves_other_book_and_session_boundaries(job):
    scheduler, book = job
    store = scheduler.store
    space = scheduler.space
    other = second(scheduler)
    tenant = store.tenant
    a = space.load_book(tenant, book.book_id)
    b = space.load_book(tenant, other.book_id)
    assert {m.digest for m in a.snapshot.files.values()} & {
        m.digest for m in b.snapshot.files.values()
    }
    packed = b.snapshot.pack()
    session = store.create("delete")
    store.submit(session, [book.book_id], "校对", "repair", "script")
    asyncio.run(scheduler.execute(store.claim()))
    with store.cursor() as cur:
        cur.execute(
            "INSERT INTO book_notes(tenant_id,book_id,content) VALUES (%s,%s,'one'),(%s,%s,'two')",
            (tenant, book.book_id, tenant, other.book_id),
        )
    with client(scheduler) as http:
        assert (
            http.post(
                "/api/books/delete", json={"book_ids": [book.book_id]}
            ).status_code
            == 200
        )
    assert store.history(session)[0]["status"] == "completed"
    with store.cursor() as cur:
        assert not cur.execute(
            "SELECT 1 FROM book_versions WHERE book_id=%s", (book.book_id,)
        ).fetchone()
        assert [
            row["book_id"]
            for row in cur.execute("SELECT book_id FROM book_notes").fetchall()
        ] == [other.book_id]
        assert cur.execute("SELECT 1 FROM agent_model_calls").fetchone()
    store.delete(session)
    with store.cursor() as cur:
        assert not cur.execute("SELECT 1 FROM agent_model_calls").fetchone()
        assert cur.execute("SELECT 1 FROM book_notes").fetchone()
    assert space.load_book(tenant, other.book_id).snapshot.pack() == packed
