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


def import_sample(client, data):
    book = client.post("/api/books", content=data, headers=HEADERS).json()
    return "/api/books/" + book["book_id"], book["current_version"]


def test_source_batch(client):
    css = "\ufeff/*样*/\r\np{color:green}\r/*😀绿*/"
    data = rewrite({"O/style.css": css.encode()})
    url, version = import_sample(client, data)
    changes = []
    for query, replacement in [
        ("绿", "红"),
        ("green", "red"),
        ("尾声", "新尾声"),
        ("样", "测试"),
    ]:
        result = client.post(
            url + "/tools/search",
            json=dict(
                scope="source",
                query=query,
                path="O/b.xhtml" if query == "尾声" else "O/style.css",
            ),
        ).json()["result"]
        hit = result["items"][0]
        changes.append(
            {k: hit[k] for k in ("path", "line", "column", "match")}
            | dict(replacement=replacement)
        )
    batch = dict(expected_version=version, changes=changes)
    preview = client.post(url + "/preview", json=batch).json()
    assert preview["paths"] == ["O/b.xhtml", "O/style.css"]
    assert len(client.get(url + "/versions").json()) == 1
    saved = client.post(url + "/patches", json=batch).json()
    assert saved["changes"] == preview["changes"]
    assert client.post(url + "/patches", json=batch).status_code == 409
    assert client.get(url).json()["chapters"][1]["paragraphs"] == ["新尾声"]
    assert (
        client.post(url + "/tools/read", json={"path": "O/style.css"}).status_code
        == 200
    )
    assert client.get(url + "/download?version=" + version).content == data


def test_preserve_source_bytes():
    from booklint.epub.snapshot import version_of
    from booklint.patch import SourcePatch, apply_batch

    raw = "\ufeff/*😀*/\r\np{color:green}\r"
    data = rewrite({"O/style.css": raw.encode()})
    patch = SourcePatch(version_of(data), "O/style.css", 2, 8, "green", "red")
    with ZipFile(BytesIO(apply_batch(data, [patch]).data)) as z:
        assert z.read(patch.path) == raw.replace("green", "red").encode()


def test_invalid_source_batch_is_atomic(client):
    data = sample()
    url, version = import_sample(client, data)
    css = dict(
        path="O/style.css", line=1, column=8, original="green", replacement="red"
    )
    xml = dict(path="O/b.xhtml", line=1, column=0, original="<", replacement="!")
    for invalid in [
        xml,
        css | dict(path="../style.css"),
        css | dict(line=2),
        css | dict(column=0),
        css | dict(replacement="a\nb"),
        css | dict(original="oops"),
        css | dict(replacement="green"),
        dict(spine_index=1, paragraph=1, start=0, original="风", replacement="雨"),
    ]:
        batch = dict(expected_version=version, changes=[invalid, css])
        assert client.post(url + "/patches", json=batch).status_code == 422
    overlap = dict(expected_version=version, changes=[css, css])
    assert client.post(url + "/patches", json=overlap).status_code == 409
    assert len(client.get(url + "/versions").json()) == 1
    assert client.get(url + "/download").content == data


def test_reject_broken_spine_reference(client):
    url, version = import_sample(client, sample())
    hit = client.post(
        url + "/tools/search",
        json=dict(query="b.xhtml", scope="source", path="O/book.opf"),
    ).json()["result"]["items"][0]
    change = {k: hit[k] for k in ("path", "line", "column", "match")}
    batch = dict(
        expected_version=version, changes=[change | dict(replacement="lost.xhtml")]
    )
    assert client.post(url + "/preview", json=batch).status_code == 422
    assert client.post(url + "/patches", json=batch).status_code == 422
    assert len(client.get(url + "/versions").json()) == 1


def create(path, content="body {}"):
    return dict(op="create", path=path, content=content)


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("../bad.css", 422),
        ("C:/bad.css", 422),
        ("a\\b.css", 422),
        ("a//b.css", 422),
        ("x.bin", 422),
        ("META-INF/encryption.xml", 422),
        ("bad.xml", 422),
        ("O/style.css", 409),
        ("o/STYLE.css", 409),
        ("O/style.css/child.css", 409),
        ("mimetype", 409),
        ("new.css", 409),
    ],
)
def test_create_is_atomic(client, path, status):
    data = sample()
    url, version = import_sample(client, data)
    batch = dict(expected_version=version, changes=[create("new.css"), create(path)])
    for route in ("/preview", "/patches"):
        assert client.post(url + route, json=batch).status_code == status
    assert len(client.get(url + "/versions").json()) == 1
    assert client.get(url + "/download").content == data


def test_create_and_repair(client):
    data = rewrite({"mimetype": None, "META-INF/container.xml": None})
    url, version = import_sample(client, data)
    batch = dict(
        expected_version=version,
        changes=[
            create("mimetype", "application/epub+zip"),
            create(
                "META-INF/container.xml",
                '<container><rootfile full-path="O/book.opf"/></container>',
            ),
            create("O/new.xhtml", "<html><body><p>新章</p></body></html>"),
        ],
    )
    hit = client.post(
        url + "/tools/search",
        json=dict(scope="source", query="b.xhtml", path="O/book.opf"),
    ).json()["result"]["items"][0]
    batch["changes"].append(
        {k: hit[k] for k in ("path", "line", "column", "match")}
        | dict(replacement="new.xhtml")
    )
    preview = client.post(url + "/preview", json=batch).json()
    assert preview["paths"] == [
        "META-INF/container.xml",
        "O/book.opf",
        "O/new.xhtml",
        "mimetype",
    ]
    assert client.get(url + "/download").content == data
    saved = client.post(url + "/patches", json=batch).json()
    assert saved["changes"] == preview["changes"]
    assert client.get(url).json()["chapters"][1]["paragraphs"] == ["新章"]
    assert client.post(url + "/patches", json=batch).status_code == 409


def test_create_mimetype_raw_archive():
    from booklint.epub.snapshot import version_of
    from booklint.patch import CreatePatch, apply_batch

    data = rewrite({"mimetype": None})
    for value in ["wrong", "application/epub+zip\n"]:
        with pytest.raises(ValueError):
            apply_batch(data, [CreatePatch(version_of(data), "mimetype", value)])
    result = apply_batch(
        data, [CreatePatch(version_of(data), "mimetype", "application/epub+zip")]
    )
    with ZipFile(BytesIO(result.data)) as z:
        assert z.namelist()[0] == "mimetype"
        assert z.read("mimetype") == b"application/epub+zip"


def test_move_rejected_batch_keeps_original(client):
    data = sample()
    url, version = import_sample(client, data)
    first = dict(op="move", path="O/style.css", destination="Styles/main.css")
    second = dict(op="move", path="O/b.xhtml", destination="O/a 1.xhtml")
    batch = dict(expected_version=version, changes=[first, second])
    for route in ("/tools/edit", "/patches"):
        assert client.post(url + route, json=batch).status_code == 409
    assert len(client.get(url + "/versions").json()) == 1
    assert client.get(url + "/download").content == data
