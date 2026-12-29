import pytest
from pydantic import ValidationError
from snapshot_fixture import snapshot
from test_epub import sample

from booklint.epub import inspect_book
from booklint.patch import Patch, PatchConflictError
from booklint.storage import (
    BookNotFoundError,
    BookRecord,
    BookVersionRecord,
    FileStore,
    StoredObject,
    VersionConflictError,
)
from booklint.tools.revisions import Batch, BookContext, commit_edits, edit
from booklint.workspace import BookWorkspace


class _MemoryRepository:
    def __init__(self) -> None:
        self.objects = {}
        self.books: dict[tuple[str, str], BookRecord] = {}
        self.versions: dict[tuple[str, str], list[BookVersionRecord]] = {}

    def register_original(
        self,
        tenant_id: str,
        book_id: str,
        title: str,
        stored: StoredObject,
    ) -> BookRecord:
        for existing in self.books.values():
            if (
                existing.tenant_id == tenant_id
                and existing.original_version == stored.version
            ):
                return existing
        record = BookRecord(
            tenant_id=tenant_id,
            book_id=book_id,
            title=title,
            original_version=stored.version,
            current_version=stored.version,
        )
        self.objects[tenant_id, book_id, stored.version] = stored
        self.books[(tenant_id, book_id)] = record
        self.versions[(tenant_id, book_id)] = [
            BookVersionRecord(
                tenant_id=tenant_id,
                book_id=book_id,
                version=stored.version,
                parent_version=None,
                kind="original",
                object_key=stored.object_key,
                size_bytes=stored.size_bytes,
            )
        ]
        return record

    def get_object(self, tenant_id, book_id, version):
        try:
            return self.objects[tenant_id, book_id, version]
        except KeyError as exc:
            raise BookNotFoundError("未找到版本") from exc

    def get_book(self, tenant_id: str, book_id: str) -> BookRecord:
        record = self.books.get((tenant_id, book_id))
        if record is None:
            raise BookNotFoundError("未找到指定书籍")
        return record

    def list_versions(self, tenant_id: str, book_id: str) -> list[BookVersionRecord]:
        return list(self.versions.get((tenant_id, book_id), []))

    def record_working_version(
        self,
        tenant_id: str,
        book_id: str,
        expected_version: str,
        stored: StoredObject,
        kind: str = "working",
    ) -> BookVersionRecord:
        record = self.get_book(tenant_id, book_id)
        if record.current_version != expected_version:
            raise VersionConflictError("书籍版本已变化，请重新读取后再提交修改")
        updated = BookRecord(
            tenant_id=tenant_id,
            book_id=book_id,
            title=record.title,
            original_version=record.original_version,
            current_version=stored.version,
        )
        self.objects[tenant_id, book_id, stored.version] = stored
        self.books[(tenant_id, book_id)] = updated
        version_record = BookVersionRecord(
            tenant_id=tenant_id,
            book_id=book_id,
            version=stored.version,
            parent_version=expected_version,
            kind=kind,  # type: ignore[arg-type]
            object_key=stored.object_key,
            size_bytes=stored.size_bytes,
        )
        self.versions[(tenant_id, book_id)].append(version_record)
        return version_record


def test_workspace_import_dedupe_and_commit_batch(tmp_path):
    store = FileStore(tmp_path)
    repo = _MemoryRepository()
    workspace = BookWorkspace(store, repo)
    data = sample()

    first = workspace.import_book("tenant-a", data, book_id="book-1")
    duplicate = workspace.import_book("tenant-a", data, book_id="book-2")
    assert duplicate.book_id == first.book_id

    loaded = workspace.load_book("tenant-a", first.book_id)
    assert loaded.version == first.original_version

    patch = Patch(first.current_version, 1, 1, 2, "起", "落")
    committed = workspace.commit_batch(
        "tenant-a", first.book_id, first.current_version, [patch]
    )[0]
    assert committed.previous_version == first.original_version
    assert committed.version_record.version != first.original_version

    latest = workspace.load_book("tenant-a", first.book_id)
    assert inspect_book(latest.snapshot)["chapters"][0]["paragraphs"] == [
        "风声落",
        "风声起",
    ]

    original = workspace.load_book(
        "tenant-a", first.book_id, version=first.original_version
    )
    assert inspect_book(original.snapshot)["chapters"][0]["paragraphs"] == [
        "风声起",
        "风声起",
    ]
    assert [v.kind for v in workspace.list_versions("tenant-a", first.book_id)] == [
        "original",
        "working",
    ]


def test_workspace_rejects_stale_and_cross_tenant_access(tmp_path):
    store = FileStore(tmp_path)
    repo = _MemoryRepository()
    workspace = BookWorkspace(store, repo)
    book = workspace.import_book("tenant-a", sample(), book_id="book-1")

    with pytest.raises(BookNotFoundError):
        workspace.load_book("tenant-b", book.book_id)
    with pytest.raises(BookNotFoundError):
        workspace.list_versions("tenant-b", book.book_id)
    with pytest.raises(BookNotFoundError):
        workspace.commit_batch(
            "tenant-b",
            book.book_id,
            book.current_version,
            [Patch(book.current_version, 1, 1, 2, "起", "落")],
        )

    committed = workspace.commit_batch(
        "tenant-a",
        book.book_id,
        book.current_version,
        [Patch(book.current_version, 1, 1, 2, "起", "落")],
    )[0]
    with pytest.raises(VersionConflictError):
        workspace.commit_batch(
            "tenant-a",
            book.book_id,
            book.original_version,
            [Patch(book.original_version, 1, 1, 2, "起", "云")],
        )
    with pytest.raises(VersionConflictError):
        workspace.commit_batch(
            "tenant-a",
            book.book_id,
            committed.version_record.version,
            [Patch(book.original_version, 1, 1, 2, "起", "云")],
        )


def test_workspace_rejects_invalid_epub_without_storing(tmp_path):
    workspace = BookWorkspace(FileStore(tmp_path), _MemoryRepository())
    with pytest.raises(Exception):  # noqa: B017
        workspace.import_book("tenant-a", b"not-an-epub")
    assert list(tmp_path.iterdir()) == []


def test_library_http(tmp_path):
    from fastapi.testclient import TestClient
    from test_epub import sample

    from booklint.app import app
    from booklint.library import current_tenant, workspace

    repository = _MemoryRepository()
    app.dependency_overrides[workspace] = lambda: BookWorkspace(
        FileStore(tmp_path), repository
    )
    client = TestClient(app)
    try:
        data = sample()
        created = client.post(
            "/api/books", content=data, headers={"Content-Type": "application/epub+zip"}
        ).json()
        url = "/api/books/" + created["book_id"]
        base = created["current_version"]
        edits = [
            dict(
                spine_index=1, paragraph=2, start=0, original="风", replacement="白云"
            ),
            dict(spine_index=1, paragraph=2, start=2, original="起", replacement="落"),
            dict(spine_index=2, paragraph=1, start=0, original="尾", replacement="回"),
        ]
        batch = dict(expected_version=base, changes=edits)
        ctx = BookContext(
            app.dependency_overrides[workspace](), current_tenant(), created["book_id"]
        )
        args = Batch.model_validate(batch)
        assert edit(ctx, args)["paths"] == ["O/a 1.xhtml", "O/b.xhtml"]
        with pytest.raises(PatchConflictError):
            commit_edits(
                ctx, Batch.model_validate({**batch, "changes": edits + [edits[0]]})
            )
        with pytest.raises(ValueError):
            commit_edits(
                ctx,
                Batch.model_validate(
                    {**batch, "changes": [{**edits[0], "original": "错"}, edits[2]]}
                ),
            )
        assert len(client.get(url + "/versions").json()) == 1
        result = commit_edits(ctx, args)
        assert result["changes"][0]["replacement"] == "白云"
        assert inspect_book(ctx.load().snapshot)["chapters"][0]["paragraphs"] == [
            "风声起",
            "白云声落",
        ]
        with pytest.raises(VersionConflictError):
            commit_edits(ctx, args)
        restore = dict(expected_version=result["version"], version=base)
        app.dependency_overrides[current_tenant] = lambda: "tenant-b"
        client.headers["X-Tenant-Id"] = "default"
        for suffix in ["", "/versions", "/download"]:
            assert client.get(url + suffix).status_code == 404
        assert client.post(url + "/restore", json=restore).status_code == 404
        del app.dependency_overrides[current_tenant]
        assert client.post(url + "/restore", json=restore).status_code == 200
        assert client.get(url + "/download").content == data
    finally:
        app.dependency_overrides.pop(current_tenant, None)
        app.dependency_overrides.pop(workspace, None)


def test_version_tools(tmp_path):
    from fastapi.testclient import TestClient
    from test_epub import sample

    from booklint.app import app
    from booklint.library import current_tenant, workspace

    space = BookWorkspace(FileStore(tmp_path), _MemoryRepository())
    app.dependency_overrides[workspace] = lambda: space
    client = TestClient(app)
    try:
        data = sample()
        book = client.post(
            "/api/books", content=data, headers={"Content-Type": "application/epub+zip"}
        ).json()
        url = "/api/books/" + book["book_id"]
        ctx = BookContext(space, current_tenant(), book["book_id"])
        base = book["current_version"]
        batch = dict(
            expected_version=base,
            changes=[
                dict(
                    spine_index=1,
                    paragraph=2,
                    start=0,
                    original="风",
                    replacement="白云",
                )
            ],
        )
        with pytest.raises(ValidationError):
            Batch.model_validate({**batch, "approved": True})
        args = Batch.model_validate(batch)
        assert edit(ctx, args)["paths"] == ["O/a 1.xhtml"]
        assert client.post(url + "/compare", json={}).json()["total"] == 0
        version = commit_edits(ctx, args)["version"]
        with pytest.raises(VersionConflictError):
            edit(ctx, args)
        page = client.post(url + "/compare", json={"limit": 1}).json()
        assert page["next_offset"] == 1 and page["items"][0]["status"] == "modified"
        item = client.post(url + "/compare", json={"offset": 1}).json()["items"][0]
        assert item["paragraph"] == 2 and item["replacement"] == "白云"
        reverse = client.post(
            url + "/compare", json=dict(base=version, target=base)
        ).json()
        assert reverse["items"][1]["replacement"] == "风"
        assert client.post(url + "/compare", json={"base": "0" * 64}).status_code == 404
        assert client.post(url + "/compare", json={"limit": 51}).status_code == 422
        details = client.get(url).json()
        assert details["version"] == version and "chapters" not in details
        assert details["spine"]["total"] == 2
        assert client.get(url, params={"version": base}).json()["version"] == base
        app.dependency_overrides[current_tenant] = lambda: "tenant-b"
        assert client.post(url + "/compare", json={}).status_code == 404
        assert client.get(url).status_code == 404
    finally:
        app.dependency_overrides.pop(current_tenant, None)
        app.dependency_overrides.pop(workspace, None)


def test_long_diff_and_raw_upload(tmp_path):
    from test_epub import sample

    from booklint.tools import run_tool
    from booklint.tools.comparison import DiffArgs
    from booklint.tools.revisions import BookContext

    data = sample()
    import pytest

    from booklint.tools import ToolError

    with pytest.raises(ToolError):
        run_tool(data, "diff", DiffArgs())
    space = BookWorkspace(FileStore(tmp_path), _MemoryRepository())
    saved = space.import_book("tenant-a", data)
    version = saved.current_version
    space.commit_batch(
        "tenant-a", saved.book_id, version, [Patch(version, 1, 2, 1, "声", "云" * 300)]
    )
    result = run_tool(
        BookContext(space, "tenant-a", saved.book_id), "diff", DiffArgs()
    )["result"]
    item = result["items"][1]
    assert item["start"] == 1 and item["original"] == "声"
    assert item["truncated"] and item["replacement_length"] == 300
    assert item["replacement"] == "云" * 256


def test_search_to_edit_and_diff_views(tmp_path):
    from test_epub import sample

    from booklint.tools import TOOLS, run_tool
    from booklint.tools.revisions import BookContext, commit_edits

    space = BookWorkspace(FileStore(tmp_path), _MemoryRepository())
    book = space.import_book("tenant-a", sample())
    context = BookContext(space, "tenant-a", book.book_id)

    def call(name, **args):
        return run_tool(context, name, TOOLS[name][0].model_validate(args))["result"]

    changes = []
    for query, replacement in [("风", "白云"), ("起", "落")]:
        hit = call("search", query=query)["items"][1]
        changes.append(
            {key: hit[key] for key in ("spine_index", "paragraph", "start", "original")}
            | {"replacement": replacement}
        )
    args = dict(expected_version=book.current_version, changes=changes)
    assert call("edit", **args)["changes"][0]["spine_index"] == 1
    commit_edits(context, TOOLS["edit"][0].model_validate(args))
    source = call("diff", view="source")["items"]
    assert any(
        item["line"] >= 1 and "风" in item["original"] and "白云" in item["replacement"]
        for item in source
    )
    assert call("diff", view="resource")["total"] == 1
    assert call("diff", view="paragraph")["total"] == 1
    page = call("diff", view="patch", limit=1)
    assert page["total"] == 2 and page["next_offset"] == 1
    second = call("diff", view="patch", offset=1)["items"][0]
    assert (
        second["start"],
        second["target_start"],
        second["original"],
        second["replacement"],
    ) == (2, 3, "起", "落")
    assert (
        call("diff", view="patch", base=page["target"], target=page["base"])["items"][
            1
        ]["start"]
        == 3
    )


def test_patch_diff_bounds():
    from booklint.tools.comparison import _spans

    (insert,) = _spans("风声", "风雨声", "patch")
    assert insert["original"] == "" and insert["replacement"] == "雨"
    (delete,) = _spans("风雨声", "风声", "patch")
    assert delete["start"] == 1 and delete["replacement"] == ""
    (long,) = _spans("甲" * 1001, "乙" * 1001, "patch")
    assert long["coarse"] and long["truncated"]


def test_cas_overlay_reuses_members_and_survives_reopen(tmp_path, monkeypatch):
    from disk_objectstore import Container

    from booklint.epub.snapshot import Snapshot
    from booklint.tools.revisions import Batch, BookContext, commit_edits, edit

    repo = _MemoryRepository()
    space = BookWorkspace(FileStore(tmp_path), repo)
    book = space.import_book("a", sample())
    container = Container(tmp_path / "tenants" / "a" / "cas")
    try:
        keys = set(container.list_all_objects())
        args = Batch(
            expected_version=book.current_version,
            changes=[
                dict(
                    spine_index=1, paragraph=2, start=2, original="起", replacement="落"
                )
            ],
        )
        ctx = BookContext(space, "a", book.book_id)
        with monkeypatch.context() as changes:

            def forbidden(*args):
                raise AssertionError("preview/commit must not pack")

            changes.setattr(Snapshot, "pack", forbidden)
            edit(ctx, args)
            assert set(container.list_all_objects()) == keys
            result = commit_edits(ctx, args)
        assert len(set(container.list_all_objects()) - keys) == 1
        assert not space.store.exists("a", result["version"])
        fresh = BookWorkspace(FileStore(tmp_path), repo)
        current = fresh.load_book("a", book.book_id)
        assert isinstance(current.snapshot, Snapshot)
        assert current.snapshot.pending == {}
        assert inspect_book(current.snapshot)["version"] == result["version"]
        assert (
            inspect_book(snapshot(fresh.download_bytes("a", current)))["chapters"][0][
                "paragraphs"
            ][1]
            == "风声落"
        )
        assert not (tmp_path / "tenants" / "b" / "cas").exists()
        with pytest.raises(BookNotFoundError):
            fresh.load_book("b", book.book_id, result["version"])
        fresh.restore("a", book.book_id, result["version"], book.original_version)
        assert fresh.load_book("a", book.book_id).version == book.original_version
        assert (
            fresh.load_book("a", book.book_id, result["version"]).version
            == result["version"]
        )
    finally:
        container.close()


def test_missing_manifest_rejects_load_and_commit(tmp_path):
    repo = _MemoryRepository()
    store = FileStore(tmp_path)
    data = sample()
    legacy = store.put("a", data)
    book = repo.register_original("a", "book", "legacy", legacy)
    space = BookWorkspace(store, repo)
    from booklint.storage import StorageError

    with pytest.raises(StorageError, match="清单"):
        space.load_book("a", "book")
    with pytest.raises(StorageError, match="清单"):
        space.commit_batch(
            "a",
            "book",
            book.original_version,
            [Patch(legacy.version, 1, 1, 2, "起", "落")],
        )
    assert not (tmp_path / "tenants" / "a" / "cas").exists()
    assert store.get("a", legacy.version) == data


def test_cas_missing_object_fails_closed(tmp_path):
    from disk_objectstore import Container

    from booklint.storage import StorageError

    space = BookWorkspace(FileStore(tmp_path), _MemoryRepository())
    book = space.import_book("a", sample())
    loaded = space.load_book("a", book.book_id)
    container = Container(tmp_path / "tenants" / "a" / "cas")
    try:
        container.delete_objects([loaded.snapshot.files["O/b.xhtml"].digest])
    finally:
        container.close()
    with pytest.raises(StorageError):
        loaded.snapshot.pack()
    assert space.download_bytes("a", loaded) == space.store.get(
        "a", book.original_version
    )


def test_registered_edit_has_no_commit_switch():
    from inspect import signature

    from booklint.tools import TOOLS
    from booklint.tools.revisions import commit_edits, edit

    assert TOOLS["edit"][1] is edit
    assert tuple(signature(edit).parameters) == ("book", "args")
    assert all(handler is not commit_edits for _, handler in TOOLS.values())


def test_check_uses_exact_original_then_packed_snapshot(tmp_path, monkeypatch):
    from io import BytesIO
    from zipfile import ZipFile

    from booklint.tools import run_tool
    from booklint.tools.check import CheckArgs

    buf = BytesIO(sample())
    with ZipFile(buf, "a") as archive:
        archive.comment = b"original archive only"
    original = buf.getvalue()
    space = BookWorkspace(FileStore(tmp_path), _MemoryRepository())
    book = space.import_book("a", original)
    ctx = BookContext(space, "a", book.book_id)
    checked = []

    def check(raw):
        checked.append(raw)
        return []

    monkeypatch.setattr("booklint.validation.check", check)
    assert ctx.load().snapshot.pack() != original
    run_tool(ctx, "check", CheckArgs())
    version = book.original_version
    space.commit_batch(
        "a", book.book_id, version, [Patch(version, 1, 1, 2, "起", "落")]
    )
    run_tool(ctx, "check", CheckArgs())
    assert checked == [original, ctx.load().snapshot.pack()]
