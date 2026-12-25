"""Coordinates tenant-scoped file storage, version metadata, and patch writes."""

from dataclasses import dataclass
from typing import Protocol
from uuid import uuid4

from .epub import inspect_book
from .patch import Patch, Revision, apply_batch
from .storage import (
    BookNotFoundError,
    BookRecord,
    BookVersionRecord,
    FileStore,
    StoredObject,
    VersionConflictError,
)
from .storage.postgres import VersionKind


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
    data: bytes


@dataclass(frozen=True)
class CommittedVersion:
    book_id: str
    previous_version: str
    version_record: BookVersionRecord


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
        metadata = inspect_book(data)
        resolved_title = (title or metadata["title"] or "未命名")[:256]
        resolved_id = book_id or uuid4().hex
        stored = self.store.put(tenant_id, data)
        return self.repository.register_original(
            tenant_id=tenant_id,
            book_id=resolved_id,
            title=resolved_title,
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
        if version is not None and version != record.current_version:
            known_versions = {
                item.version
                for item in self.repository.list_versions(tenant_id, book_id)
            }
            if version not in known_versions:
                raise BookNotFoundError("未找到指定书籍版本")
        data = self.store.get(tenant_id, target_version)
        return LoadedBook(record=record, version=target_version, data=data)

    def list_versions(self, tenant_id: str, book_id: str) -> list[BookVersionRecord]:
        # Verify ownership so unauthorized callers get BookNotFoundError, not [].
        self.repository.get_book(tenant_id, book_id)
        return self.repository.list_versions(tenant_id, book_id)

    def commit_patch(
        self,
        tenant_id: str,
        book_id: str,
        expected_version: str,
        patch: Patch,
    ) -> CommittedVersion:
        return self.commit_batch(tenant_id, book_id, expected_version, [patch])[0]

    def commit_batch(
        self, tenant_id: str, book_id: str, expected_version: str, patches: list[Patch]
    ) -> tuple[CommittedVersion, Revision]:
        current = self.load_book(tenant_id, book_id)
        if current.version != expected_version or any(
            p.version != expected_version for p in patches
        ):
            raise VersionConflictError("书籍版本已变化，请重新读取后再提交修改")
        revision = apply_batch(current.data, patches)
        stored = self.store.put(tenant_id, revision.data)
        version = self.repository.record_working_version(
            tenant_id=tenant_id,
            book_id=book_id,
            expected_version=expected_version,
            stored=stored,
            kind="working",
        )
        return CommittedVersion(book_id, expected_version, version), revision

    def restore(
        self, tenant_id: str, book_id: str, expected_version: str, version: str
    ) -> str:
        target = self.load_book(tenant_id, book_id, version)
        if target.record.current_version != expected_version:
            raise VersionConflictError("书籍版本已变化")
        stored = self.store.put(tenant_id, target.data)
        self.repository.record_working_version(
            tenant_id=tenant_id,
            book_id=book_id,
            expected_version=expected_version,
            stored=stored,
        )
        return target.version
