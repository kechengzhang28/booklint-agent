"""Tenant-isolated, content-addressed file storage for EPUB versions."""

from .files import DEFAULT_TENANT_ID, FileStore, StorageError, StoredObject

__all__ = ["DEFAULT_TENANT_ID", "FileStore", "StorageError", "StoredObject"]
