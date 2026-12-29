"""Damaged package structure is recoverable, unsafe ZIP inputs are not."""

from io import BytesIO
from zipfile import ZipFile, ZipInfo

import pytest
from fastapi.testclient import TestClient
from lxml.etree import XMLSyntaxError
from test_epub import sample
from test_workspace import _MemoryRepository

from booklint.app import app
from booklint.library import current_tenant, workspace
from booklint.patch import PatchConflictError
from booklint.storage import FileStore, VersionConflictError
from booklint.tools import TOOLS, run_tool
from booklint.tools.revisions import Batch, BookContext, commit_edits, edit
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


def context(client, url):
    return BookContext(
        client.app.dependency_overrides[workspace](),
        current_tenant(),
        url.rsplit("/", 1)[1],
    )


def tool(book, name, **params):
    schema, _ = TOOLS[name]
    return run_tool(book, name, schema.model_validate(params))["result"]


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
    assert client.post("/api/epub/validate", content=data).status_code == 422
    book = client.post("/api/books", content=data, headers=HEADERS).json()
    url = "/api/books/" + book["book_id"]

    def call(name, **params):
        return tool(context(client, url), name, **params)

    info = call("inspect")
    assert info["stage"] == stage and info["status"] == "container_only"
    assert info["spine"] is None and info["version"] == book["current_version"]
    assert client.get(url).json()["status"] == "container_only"
    first = call("list", view="container", limit=2)
    assert first["next_offset"] == 2
    rest = call("list", view="container", offset=2)
    with ZipFile(BytesIO(data)) as archive:
        assert [i["path"] for i in first["items"] + rest["items"]] == archive.namelist()
    assert call("read", path="O/b.xhtml")["items"]
    assert call("search", scope="source", query="尾声")["total"] == 1
    with pytest.raises(ValueError):
        call("read", spine_index=1)
    with pytest.raises(ValueError):
        call("search", query="尾声")
    change = dict(spine_index=1, paragraph=1, start=0, original="风", replacement="雨")
    batch = dict(expected_version=book["current_version"], changes=[change])
    with pytest.raises(ValueError):
        call("edit", **batch)
    with pytest.raises(ValueError):
        commit_edits(context(client, url), Batch.model_validate(batch))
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
    assert client.post("/api/epub/validate", content=data).status_code == 422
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
        result = tool(
            context(client, url),
            "search",
            scope="source",
            query=query,
            path="O/b.xhtml" if query == "尾声" else "O/style.css",
        )
        hit = result["items"][0]
        changes.append(
            {k: hit[k] for k in ("path", "line", "column", "original")}
            | dict(replacement=replacement)
        )
    batch = dict(expected_version=version, changes=changes)
    preview = edit(context(client, url), Batch.model_validate(batch))
    assert preview["paths"] == ["O/b.xhtml", "O/style.css"]
    assert len(client.get(url + "/versions").json()) == 1
    saved = commit_edits(context(client, url), Batch.model_validate(batch))
    assert saved["changes"] == preview["changes"]
    with pytest.raises(VersionConflictError):
        commit_edits(context(client, url), Batch.model_validate(batch))
    assert [
        item["text"]
        for item in tool(context(client, url), "read", spine_index=2)["items"]
    ] == ["新尾声"]
    assert tool(context(client, url), "read", path="O/style.css")["items"]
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
        with pytest.raises((ValueError, XMLSyntaxError)):
            commit_edits(context(client, url), Batch.model_validate(batch))
    overlap = dict(expected_version=version, changes=[css, css])
    with pytest.raises(PatchConflictError):
        commit_edits(context(client, url), Batch.model_validate(overlap))
    assert len(client.get(url + "/versions").json()) == 1
    assert client.get(url + "/download").content == data


def test_reject_broken_spine_reference(client):
    url, version = import_sample(client, sample())
    hit = tool(
        context(client, url),
        "search",
        query="b.xhtml",
        scope="source",
        path="O/book.opf",
    )["items"][0]
    change = {k: hit[k] for k in ("path", "line", "column", "original")}
    batch = dict(
        expected_version=version, changes=[change | dict(replacement="lost.xhtml")]
    )
    with pytest.raises(ValueError):
        edit(context(client, url), Batch.model_validate(batch))
    with pytest.raises(ValueError):
        commit_edits(context(client, url), Batch.model_validate(batch))
    assert len(client.get(url + "/versions").json()) == 1


def create(path, content="body {}"):
    return dict(op="create", path=path, content=content)


@pytest.mark.parametrize(
    ("path", "error"),
    [
        ("../bad.css", ValueError),
        ("C:/bad.css", ValueError),
        ("a\\b.css", ValueError),
        ("a//b.css", ValueError),
        ("x.bin", ValueError),
        ("META-INF/encryption.xml", ValueError),
        ("bad.xml", XMLSyntaxError),
        ("O/style.css", PatchConflictError),
        ("o/STYLE.css", PatchConflictError),
        ("O/style.css/child.css", PatchConflictError),
        ("mimetype", PatchConflictError),
        ("new.css", PatchConflictError),
    ],
)
def test_create_is_atomic(client, path, error):
    data = sample()
    url, version = import_sample(client, data)
    batch = dict(expected_version=version, changes=[create("new.css"), create(path)])
    for operation in (edit, commit_edits):
        with pytest.raises(error):
            operation(context(client, url), Batch.model_validate(batch))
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
    hit = tool(
        context(client, url),
        "search",
        scope="source",
        query="b.xhtml",
        path="O/book.opf",
    )["items"][0]
    batch["changes"].append(
        {k: hit[k] for k in ("path", "line", "column", "original")}
        | dict(replacement="new.xhtml")
    )
    preview = edit(context(client, url), Batch.model_validate(batch))
    assert preview["paths"] == [
        "META-INF/container.xml",
        "O/book.opf",
        "O/new.xhtml",
        "mimetype",
    ]
    assert client.get(url + "/download").content == data
    saved = commit_edits(context(client, url), Batch.model_validate(batch))
    assert saved["changes"] == preview["changes"]
    assert [
        item["text"]
        for item in tool(context(client, url), "read", spine_index=2)["items"]
    ] == ["新章"]
    with pytest.raises(VersionConflictError):
        commit_edits(context(client, url), Batch.model_validate(batch))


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
    for operation in (edit, commit_edits):
        with pytest.raises(PatchConflictError):
            operation(context(client, url), Batch.model_validate(batch))
    assert len(client.get(url + "/versions").json()) == 1
    assert client.get(url + "/download").content == data
