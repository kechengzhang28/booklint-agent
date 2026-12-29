"""Coordinates tenant-scoped file storage, version metadata, and patch writes."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import uuid4

from .epub import inspect_book
from .epub.snapshot import Snapshot, encode
from .patch import Change, Revision, apply_batch
from .storage import (
    BookNotFoundError,
    BookRecord,
    BookVersionRecord,
    FileStore,
    StorageError,
    StoredObject,
    VersionConflictError,
)
from .storage.cas import ObjectStore
from .storage.postgres import PostgresBookRepository, VersionKind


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
    data: bytes | Snapshot
    stored: StoredObject


@dataclass(frozen=True)
class CommittedVersion:
    book_id: str
    previous_version: str
    version_record: BookVersionRecord


@dataclass(frozen=True)
class Candidate:
    """One in-memory preview. Checkpoints persist only the resolved edits."""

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
            and isinstance(previous.revision.data, Snapshot)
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
            apply_batch(current.data, patches),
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
        metadata = inspect_book(data, tolerant=True)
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
        if stored.object_key.startswith("cas:") and not stored.manifest:
            raise StorageError("缺少工作版本清单")
        if stored.manifest is not None:
            data = ObjectStore(self.store.root, tenant_id).load(stored)
        else:
            # Legacy v1 records retain the exact archive and its digest.
            data = self.store.get(tenant_id, target_version)
        return LoadedBook(record, target_version, data, stored)

    def download_bytes(self, tenant_id: str, target: LoadedBook) -> bytes:
        if target.record.tenant_id != tenant_id:
            raise BookNotFoundError("书籍不存在")
        if target.version == target.record.original_version:
            return self.store.get(tenant_id, target.version)
        return target.data.pack() if isinstance(target.data, Snapshot) else target.data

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
        source = current
        if isinstance(current.data, bytes):
            source = replace(
                current, data=objects.ingest(current.data, current.version)
            )
        revision = Candidate.prepare(source, patches, candidate).revision
        if validate is not None:
            validate(current, revision)
        callbacks = {}
        if on_publish is not None:
            callbacks["on_publish"] = lambda cur, version: on_publish(
                cur, version, revision.paths
            )
        stored = objects.persist(revision.data)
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
        if isinstance(target.data, Snapshot):
            with target.data.open() as archive:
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
