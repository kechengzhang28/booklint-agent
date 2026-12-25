"""Immutable, tenant-scoped EPUB file store backed by a local directory."""

import os
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..epub import LIMIT

DEFAULT_TENANT_ID = "default"
MAX_OBJECT_BYTES = LIMIT
TENANT_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
VERSION_PATTERN = re.compile(r"^[a-f0-9]{64}$")
TENANTS_DIR = "tenants"
OBJECTS_DIR = "objects"
TMP_DIR = "tmp"
EPUB_SUFFIX = ".epub"


class StorageError(ValueError):
    """Expected storage errors safe to surface to callers."""


@dataclass(frozen=True)
class StoredObject:
    tenant_id: str
    version: str
    size_bytes: int
    object_key: str
    manifest: list[list] | None = None


def _validate_tenant_id(tenant_id: str) -> None:
    if not TENANT_ID_PATTERN.fullmatch(tenant_id):
        raise StorageError("无效的租户标识")


def _validate_version(version: str) -> None:
    if not VERSION_PATTERN.fullmatch(version):
        raise StorageError("无效的版本标识")


class FileStore:
    """Stores immutable EPUB blobs at tenants/<tenant>/objects/<prefix>/<sha256>.epub."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def _object_path(self, tenant_id: str, version: str) -> tuple[str, Path]:
        _validate_tenant_id(tenant_id)
        _validate_version(version)
        object_key = (
            f"{TENANTS_DIR}/{tenant_id}/{OBJECTS_DIR}/{version[:2]}/"
            f"{version}{EPUB_SUFFIX}"
        )
        target = (self.root / object_key).resolve()
        # Defense-in-depth against unexpected symlink escapes outside data root.
        if not target.is_relative_to(self.root):
            raise StorageError("存储路径超出根目录")
        return object_key, target

    def exists(self, tenant_id: str, version: str) -> bool:
        _, target = self._object_path(tenant_id, version)
        return target.is_file()

    def put(self, tenant_id: str, data: bytes) -> StoredObject:
        _validate_tenant_id(tenant_id)
        if not data:
            raise StorageError("不能存储空文件")
        if len(data) > MAX_OBJECT_BYTES:
            raise StorageError("文件超过 64 MiB")

        version = sha256(data).hexdigest()
        object_key, target = self._object_path(tenant_id, version)
        if target.is_file():
            return StoredObject(
                tenant_id=tenant_id,
                version=version,
                size_bytes=target.stat().st_size,
                object_key=object_key,
            )

        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_dir = self.root / TENANTS_DIR / tenant_id / TMP_DIR
        tmp_dir.mkdir(parents=True, exist_ok=True)

        tmp_path: Path | None = None
        try:
            with NamedTemporaryFile(
                mode="wb",
                dir=tmp_dir,
                prefix=f"{version[:8]}-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

        return StoredObject(
            tenant_id=tenant_id,
            version=version,
            size_bytes=len(data),
            object_key=object_key,
        )

    def get(self, tenant_id: str, version: str) -> bytes:
        _, target = self._object_path(tenant_id, version)
        if not target.is_file():
            raise StorageError("未找到指定版本的书籍文件")
        data = target.read_bytes()
        if sha256(data).hexdigest() != version:
            raise StorageError("存储文件内容校验失败")
        return data
