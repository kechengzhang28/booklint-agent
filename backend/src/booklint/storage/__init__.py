"""Tenant-isolated, content-addressed file storage and PostgreSQL index."""

from .files import DEFAULT_TENANT_ID, FileStore, StorageError, StoredObject
from .postgres import (
    BookNotFoundError,
    BookRecord,
    BookVersionRecord,
    PostgresBookRepository,
    VersionConflictError,
    load_schema_sql,
)

__all__ = [
    "DEFAULT_TENANT_ID",
    "BookNotFoundError",
    "BookRecord",
    "BookVersionRecord",
    "FileStore",
    "PostgresBookRepository",
    "StorageError",
    "StoredObject",
    "VersionConflictError",
    "load_schema_sql",
]
