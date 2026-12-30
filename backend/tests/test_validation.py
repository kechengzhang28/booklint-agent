import json
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Event
from types import SimpleNamespace
from uuid import uuid4
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from test_epub import sample
from test_workspace import _MemoryRepository

from booklint import sessions, validation
from booklint.app import app
from booklint.library import workspace
from booklint.patch import Patch
from booklint.storage import FileStore
from booklint.workspace import BookWorkspace


@pytest.fixture
def jar(tmp_path, monkeypatch):
    path = tmp_path / "validator.jar"
    path.write_bytes(b"v1")
    monkeypatch.setenv("EPUBCHECK_JAR", str(path))
    monkeypatch.setattr(validation, "_reports", OrderedDict())
    return path


def test_cache_key_eviction_and_isolation(jar, monkeypatch):
    calls = []

    def run(data, path):
        calls.append(data)
        return [{"locations": [{"line": 1}]}]

    monkeypatch.setattr(validation, "_run", run)
    monkeypatch.setattr(validation, "MAX_REPORTS", 2)
    validation.check(b"a")[0]["locations"].clear()
    validation.check(b"b")
    assert validation.check(b"a")[0]["locations"]
    validation.check(b"c")
    validation.check(b"b")
    assert calls == [b"a", b"b", b"c", b"b"]
    jar.write_bytes(b"new version")
    validation.check(b"b")
    monkeypatch.setattr(validation, "MAX_REPORT_BYTES", 1)
    validation.check(b"large")
    validation.check(b"large")
    assert calls[4:] == [b"b", b"large", b"large"]


def test_timeout_is_retryable(jar, monkeypatch):
    monkeypatch.setattr(validation, "WAIT_SECONDS", 0)
    client = TestClient(app)
    with validation._runner:
        assert client.post("/api/epub/validate", content=sample()).status_code == 503

    def fail(*args, **kwargs):
        raise validation.subprocess.TimeoutExpired("java", 60)

    monkeypatch.setattr(validation.subprocess, "run", fail)
    with pytest.raises(validation.CheckUnavailableError):
        validation.check(b"a")
    monkeypatch.setattr(validation, "_run", lambda *_: [])
    assert validation.check(b"a") == []


def test_no_warning_regression(monkeypatch):
    warning = {"level": "WARNING", "message": "w", "code": "X", "locations": []}
    reports = {b"original": [warning], b"parent": [], b"revised": [warning]}
    monkeypatch.setattr(validation, "check", reports.__getitem__)
    assert validation.validate_revision(b"original", b"revised") == (1, 1)
    with pytest.raises(validation.RevisionRejectedError):
        validation.validate_revision(b"original", b"revised", parent=b"parent")
    reports[b"revised"].append(warning)
    with pytest.raises(validation.RevisionRejectedError):
        validation.validate_revision(b"original", b"revised")


def test_concurrent_delivery_and_check(jar, tmp_path, monkeypatch):
    space = BookWorkspace(FileStore(tmp_path), _MemoryRepository())
    book = space.import_book("default", sample())
    key = book.book_id
    base = book.original_version
    entered, release = Event(), Event()
    calls = []

    def run(data, path):
        calls.append(data)
        if data == b"busy":
            entered.set()
            assert release.wait(10)
        return []

    monkeypatch.setattr(validation, "_run", run)
    _, revision = space.commit_batch(
        "default",
        key,
        base,
        [Patch(base, 1, 1, 2, "起", "落")],
        validate=lambda current, rev: space.validate_publication(
            "default", current, rev.snapshot.pack()
        ),
    )
    version = space.load_book("default", key).version
    report = dict(
        books=[dict(book_id=key, version=version, status="published", eligible=True)],
        summary="ok",
        usage=dict(calls=0, input_tokens=0, output_tokens=0),
    )
    runtime = SimpleNamespace(space=space, store=SimpleNamespace(tenant="default"))
    monkeypatch.setitem(app.dependency_overrides, workspace, lambda: space)
    monkeypatch.setitem(
        app.dependency_overrides, sessions.get_scheduler, lambda: runtime
    )
    monkeypatch.setattr(sessions, "report_for", lambda *_: report)
    client = TestClient(app)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(validation.check, b"busy")
        try:
            assert entered.wait(3)
            same = pool.submit(validation.check, b"busy")
            other = pool.submit(validation.check, b"other")
            download = client.get(f"/api/books/{key}/download")
            assert download.status_code == 200
            assert download.headers["X-Issues-After"] == "0"
            assert download.content == revision.snapshot.pack()
            bundle = client.post(
                f"/api/sessions/runs/{uuid4()}/bundle", json={"book_ids": [key]}
            )
            assert bundle.status_code == 200
            with ZipFile(BytesIO(bundle.content)) as archive:
                assert archive.read("book-001.epub") == download.content
                assert not json.loads(archive.read("manifest.json"))["omitted"]
            assert not other.done() and not same.done()
        finally:
            release.set()
        assert first.result() == same.result() == other.result() == []
    assert len(calls) == 4
    assert calls[-2:] == [b"busy", b"other"]
