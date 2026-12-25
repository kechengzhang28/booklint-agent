import pytest
from test_epub import sample

from booklint.epub import inspect_book
from booklint.patch import Patch
from booklint.storage import (
    BookNotFoundError,
    BookRecord,
    BookVersionRecord,
    FileStore,
    StoredObject,
    VersionConflictError,
)
from booklint.workspace import BookWorkspace


class _MemoryRepository:
    def __init__(self) -> None:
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


def test_workspace_import_dedupe_and_commit_patch(tmp_path):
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
    committed = workspace.commit_patch(
        "tenant-a", first.book_id, first.current_version, patch
    )
    assert committed.previous_version == first.original_version
    assert committed.version_record.version != first.original_version

    latest = workspace.load_book("tenant-a", first.book_id)
    assert inspect_book(latest.data)["chapters"][0]["paragraphs"] == [
        "风声落",
        "风声起",
    ]

    original = workspace.load_book(
        "tenant-a", first.book_id, version=first.original_version
    )
    assert inspect_book(original.data)["chapters"][0]["paragraphs"] == [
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
        workspace.commit_patch(
            "tenant-b",
            book.book_id,
            book.current_version,
            Patch(book.current_version, 1, 1, 2, "起", "落"),
        )

    committed = workspace.commit_patch(
        "tenant-a",
        book.book_id,
        book.current_version,
        Patch(book.current_version, 1, 1, 2, "起", "落"),
    )
    with pytest.raises(VersionConflictError):
        workspace.commit_patch(
            "tenant-a",
            book.book_id,
            book.original_version,
            Patch(book.original_version, 1, 1, 2, "起", "云"),
        )
    with pytest.raises(VersionConflictError):
        workspace.commit_patch(
            "tenant-a",
            book.book_id,
            committed.version_record.version,
            Patch(book.original_version, 1, 1, 2, "起", "云"),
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
            dict(chapter=1, paragraph=2, start=0, original="风", replacement="白云"),
            dict(chapter=1, paragraph=2, start=2, original="起", replacement="落"),
            dict(chapter=2, paragraph=1, start=0, original="尾", replacement="回"),
        ]
        batch = dict(expected_version=base, changes=edits)
        assert client.post(url + "/preview", json=batch).json()["paths"] == [
            "O/a 1.xhtml",
            "O/b.xhtml",
        ]
        assert (
            client.post(
                url + "/patches", json={**batch, "changes": edits + [edits[0]]}
            ).status_code
            == 409
        )
        assert (
            client.post(
                url + "/patches",
                json={**batch, "changes": [{**edits[0], "original": "错"}, edits[2]]},
            ).status_code
            == 422
        )
        assert len(client.get(url + "/versions").json()) == 1
        result = client.post(url + "/patches", json=batch).json()
        assert result["changes"][0]["replacement"] == "白云"
        assert client.get(url).json()["chapters"][0]["paragraphs"] == [
            "风声起",
            "白云声落",
        ]
        assert client.post(url + "/patches", json=batch).status_code == 409
        restore = dict(expected_version=result["version"], version=base)
        app.dependency_overrides[current_tenant] = lambda: "tenant-b"
        client.headers["X-Tenant-Id"] = "default"
        for suffix in ["", "/versions", "/download"]:
            assert client.get(url + suffix).status_code == 404
        for suffix, body in [
            ("/restore", restore),
            ("/patches", batch),
            ("/preview", batch),
        ]:
            assert client.post(url + suffix, json=body).status_code == 404
        del app.dependency_overrides[current_tenant]
        assert client.post(url + "/restore", json=restore).status_code == 200
        assert client.get(url + "/download").content == data
    finally:
        app.dependency_overrides.pop(current_tenant, None)
        app.dependency_overrides.pop(workspace, None)
