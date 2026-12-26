"""Damaged package structure is recoverable, unsafe ZIP inputs are not."""

from io import BytesIO
from zipfile import ZipFile, ZipInfo

import pytest
from fastapi.testclient import TestClient
from test_epub import sample
from test_workspace import _MemoryRepository

from booklint.app import app
from booklint.library import workspace
from booklint.storage import FileStore
from booklint.workspace import BookWorkspace

HEADERS = {"Content-Type": "application/epub+zip"}


def rewrite(changes):
    buf = BytesIO()
    with ZipFile(BytesIO(sample())) as src, ZipFile(buf, "w") as dest:
        for path in src.namelist():
            data = changes.get(path, src.read(path))
            if data is not None:
                dest.writestr(path, data)
    return buf.getvalue()


@pytest.fixture
def client(tmp_path, monkeypatch):
    space = BookWorkspace(FileStore(tmp_path), _MemoryRepository())
    monkeypatch.setitem(app.dependency_overrides, workspace, lambda: space)
    with TestClient(app) as http:
        yield http


@pytest.mark.parametrize(
    ("changes", "stage"),
    [
        ({"mimetype": None}, "mimetype"),
        ({"mimetype": b"wrong"}, "mimetype"),
        ({"META-INF/container.xml": None}, "container"),
        ({"META-INF/container.xml": b"<bad"}, "container"),
        ({"O/book.opf": None}, "package"),
        ({"O/book.opf": b"<bad"}, "package"),
        ({"O/book.opf": b"<package/>"}, "spine"),
    ],
)
def test_file_diagnostics(client, changes, stage):
    data = rewrite(changes)
    assert client.post("/api/epub/inspect", content=data).status_code == 422
    book = client.post("/api/books", content=data, headers=HEADERS).json()
    url = "/api/books/" + book["book_id"]

    def call(name, **params):
        return client.post(url + "/tools/" + name, json=params)

    info = call("inspect").json()["result"]
    assert info["stage"] == stage and info["status"] == "container_only"
    assert info["spine"] is None and info["version"] == book["current_version"]
    assert client.get(url).json()["status"] == "container_only"
    first = call("list", view="container", limit=2).json()["result"]
    assert first["next_offset"] == 2
    rest = call("list", view="container", offset=2).json()["result"]
    with ZipFile(BytesIO(data)) as archive:
        assert [i["path"] for i in first["items"] + rest["items"]] == archive.namelist()
    assert call("read", path="O/b.xhtml").status_code == 200
    assert call("search", scope="source", query="尾声").json()["result"]["total"] == 1
    assert call("read", spine_index=1).status_code == 422
    assert call("search", query="尾声").status_code == 422
    change = dict(spine_index=1, paragraph=1, start=0, original="风", replacement="雨")
    batch = dict(expected_version=book["current_version"], changes=[change])
    assert call("edit", **batch).status_code == 422
    assert client.post(url + "/patches", json=batch).status_code == 422
    assert len(client.get(url + "/versions").json()) == 1
    assert client.get(url + "/download").content == data


@pytest.mark.parametrize(
    "name",
    [
        "../evil",
        "/abs",
        "C:/drive",
        "a\\b",
        "a//b",
        "link",
        "ordinary.txt",
        "duplicate",
    ],
)
def test_reject_unsafe_or_unrelated_zip(client, tmp_path, name):
    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        if name != "ordinary.txt":
            archive.writestr("META-INF/container.xml", "<bad")
        info = ZipInfo(name)
        info.filename = (
            name  # Preserve backslashes on Windows when writing the fixture.
        )
        if name == "link":
            info.create_system = 3
            info.external_attr = 0o120777 << 16
        archive.writestr(info, b"x")
        if name == "duplicate":
            with pytest.warns(UserWarning):
                archive.writestr(name, b"y")
    data = buf.getvalue()
    assert client.post("/api/books", content=data, headers=HEADERS).status_code == 422
    assert client.post("/api/dev/tools/inspect", content=data).status_code == 422
    assert not list(tmp_path.iterdir())
