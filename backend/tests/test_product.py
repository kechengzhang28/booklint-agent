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
    task = store.submit(key, book.book_id, "proof", "report", "script")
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
        assert http.get("/api/sessions/usage").json()[0]["usage"]["calls"] == 3


def test_declared_cover(job):
    scheduler, _ = job
    data = (
        Path(__file__).resolve().parents[2] / "cases/001-lighthouse/original.epub"
    ).read_bytes()
    book = scheduler.space.import_book(scheduler.store.tenant, data)
    with client(scheduler) as http:
        cover = http.get("/api/books/" + book.book_id + "/cover")
        assert cover.headers["content-type"] == "image/png"
        assert cover.content.startswith(b"\x89PNG")
