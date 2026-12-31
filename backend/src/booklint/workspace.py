"""Coordinates tenant-scoped file storage, version metadata, and patch writes."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import uuid4

from .epub.inspector import inspect_archive
from .epub.snapshot import Snapshot, encode
from .patch import Change, Revision, apply_batch
from .storage import (
    BookNotFoundError,
    BookRecord,
    BookVersionRecord,
    FileStore,
    StoredObject,
    VersionConflictError,
)
from .storage.cas import ObjectStore
from .storage.postgres import PostgresBookRepository, VersionKind
from .validation import validate_revision


@dataclass(frozen=True)
class Export:
    data: bytes
    version: str
    counts: tuple[int, int] | None


class BookRepository(Protocol):
    """Minimal persistence contract required by BookWorkspace."""

    def register_original(
        self,
        tenant_id: str,
        book_id: str,
        title: str,
        stored: StoredObject,
    ) -> BookRecord: ...

    def get_book(self, tenant_id: str, book_id: str) -> BookRecord: ...

    def get_object(
        self, tenant_id: str, book_id: str, version: str
    ) -> StoredObject: ...

    def list_versions(
        self, tenant_id: str, book_id: str
    ) -> list[BookVersionRecord]: ...

    def record_working_version(
        self,
        tenant_id: str,
        book_id: str,
        expected_version: str,
        stored: StoredObject,
        kind: VersionKind = "working",
    ) -> BookVersionRecord: ...


@dataclass(frozen=True)
class LoadedBook:
    record: BookRecord
    version: str
    snapshot: Snapshot
    stored: StoredObject


@dataclass(frozen=True)
class CommittedVersion:
    book_id: str
    previous_version: str
    version_record: BookVersionRecord


@dataclass(frozen=True)
class Candidate:
    """One in-memory preview scoped to its book and exact source snapshot."""

    tenant: str
    book_id: str
    version: str
    patches: tuple[Change, ...]
    revision: Revision

    @classmethod
    def prepare(
        cls,
        current: LoadedBook,
        patches: list[Change],
        previous: "Candidate | None" = None,
    ):
        record = current.record
        if (
            previous is not None
            and previous.tenant == record.tenant_id
            and previous.book_id == record.book_id
            and previous.version == current.version
            and previous.patches == tuple(patches)
        ):
            return previous
        return cls(
            record.tenant_id,
            record.book_id,
            current.version,
            tuple(patches),
            apply_batch(current.snapshot, patches),
        )


class BookWorkspace:
    """Single entry point for reading and revising persisted EPUB working copies."""

    def __init__(self, store: FileStore, repository: BookRepository) -> None:
        self.store = store
        self.repository = repository

    def import_book(
        self,
        tenant_id: str,
        data: bytes,
        *,
        book_id: str | None = None,
        title: str | None = None,
    ) -> BookRecord:
        metadata = inspect_archive(data, tolerant=True)
        resolved_title = (title or metadata["title"] or "未命名")[:256]
        resolved_id = book_id or uuid4().hex
        stored = self.store.put(tenant_id, data)
        tree = ObjectStore(self.store.root, tenant_id).ingest(data, stored.version)
        stored = replace(stored, manifest=encode(tree.files))
        return self.repository.register_original(
            tenant_id=tenant_id,
            book_id=resolved_id,
            title=resolved_title,
            **(
                dict(author=metadata.get("author"), language=metadata.get("language"))
                if isinstance(self.repository, PostgresBookRepository)
                else {}
            ),
            stored=stored,
        )

    def load_book(
        self,
        tenant_id: str,
        book_id: str,
        version: str | None = None,
    ) -> LoadedBook:
        record = self.repository.get_book(tenant_id, book_id)
        target_version = version or record.current_version
        stored = self.repository.get_object(tenant_id, book_id, target_version)
        data = ObjectStore(self.store.root, tenant_id).load(stored)
        return LoadedBook(record, target_version, data, stored)

    def download_bytes(self, tenant_id: str, target: LoadedBook) -> bytes:
        if target.record.tenant_id != tenant_id:
            raise BookNotFoundError("书籍不存在")
        if target.version == target.record.original_version:
            return self.store.get(tenant_id, target.version)
        return target.snapshot.pack()

    def validate_publication(self, tenant_id: str, base: LoadedBook, revised: bytes):
        original = self.store.get(tenant_id, base.record.original_version)
        parent = (
            None
            if base.version == base.record.original_version
            else self.download_bytes(tenant_id, base)
        )
        return validate_revision(original, revised, parent=parent)

    def export(
        self, tenant_id: str, book_id: str, version: str | None = None
    ) -> Export:
        target = self.load_book(tenant_id, book_id, version)
        data = self.download_bytes(tenant_id, target)
        counts = None
        if target.version != target.record.original_version:
            original = self.store.get(tenant_id, target.record.original_version)
            counts = validate_revision(original, data)
        return Export(data, target.version, counts)

    def list_versions(self, tenant_id: str, book_id: str) -> list[BookVersionRecord]:
        # Verify ownership so unauthorized callers get BookNotFoundError, not [].
        self.repository.get_book(tenant_id, book_id)
        return self.repository.list_versions(tenant_id, book_id)

    def commit_batch(
        self,
        tenant_id: str,
        book_id: str,
        expected_version: str,
        patches: list[Change],
        *,
        candidate: Candidate | None = None,
        validate: Callable[[LoadedBook, Revision], None] | None = None,
        on_publish=None,
    ) -> tuple[CommittedVersion, Revision]:
        current = self.load_book(tenant_id, book_id)
        if current.version != expected_version or any(
            p.version != expected_version for p in patches
        ):
            raise VersionConflictError("书籍版本已变化，请重新读取后再提交修改")
        objects = ObjectStore(self.store.root, tenant_id)
        revision = Candidate.prepare(current, patches, candidate).revision
        if validate is not None:
            validate(current, revision)
        callbacks = {}
        if on_publish is not None:
            callbacks["on_publish"] = lambda cur, version: on_publish(
                cur, version, revision.paths
            )
        stored = objects.persist(revision.snapshot)
        version = self.repository.record_working_version(
            tenant_id=tenant_id,
            book_id=book_id,
            expected_version=expected_version,
            stored=stored,
            kind="working",
            **callbacks,
        )
        return CommittedVersion(book_id, expected_version, version), revision

    def restore(
        self, tenant_id: str, book_id: str, expected_version: str, version: str
    ) -> str:
        target = self.load_book(tenant_id, book_id, version)
        if target.record.current_version != expected_version:
            raise VersionConflictError("书籍版本已变化")
        if target.version == target.record.original_version:
            self.store.get(tenant_id, target.version)
        with target.snapshot.open() as archive:
            for path in archive.namelist():
                archive.read(path)
        stored = target.stored
        self.repository.record_working_version(
            tenant_id=tenant_id,
            book_id=book_id,
            expected_version=expected_version,
            stored=stored,
        )
        return target.version
