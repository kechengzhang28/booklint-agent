"""Tenant-specific disk-objectstore containers. Caller checks book ownership first."""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from disk_objectstore import Container
from disk_objectstore.exceptions import NotExistent

from ..epub import open_epub
from ..epub.snapshot import Member, Snapshot, encode, identity
from .files import StorageError, StoredObject, _validate_tenant_id, _validate_version


class ObjectStore:
    def __init__(self, root: Path, tenant: str):
        _validate_tenant_id(tenant)
        self.tenant = tenant
        self.path = root / "tenants" / tenant / "cas"
        if self.path.resolve() != self.path:
            raise StorageError("对象库路径异常")

    @contextmanager
    def _container(self, *, create=False):
        if create and not self.path.exists():
            # Publish a fully initialized directory even on simultaneous first import.
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=self.path.parent) as tmp:
                fresh = Container(Path(tmp) / "new")
                try:
                    fresh.init_container()
                finally:
                    fresh.close()
                try:
                    (Path(tmp) / "new").rename(self.path)
                except OSError:
                    if not self.path.is_dir():
                        raise
        container = Container(self.path)
        try:
            if not container.is_initialised:
                raise StorageError("对象库尚未初始化")
            yield container
        finally:
            container.close()

    @contextmanager
    def reader(self):
        with self._container() as store:

            def fetch(digest: str) -> bytes:
                _validate_version(digest)
                try:
                    data = store.get_object_content(digest)
                except NotExistent as exc:
                    raise StorageError("缺少文件对象") from exc
                if sha256(data).hexdigest() != digest:
                    raise StorageError("对象校验失败")
                return data

            yield fetch

    def ingest(self, data: bytes, version: str) -> Snapshot:
        files = {}
        with open_epub(data) as archive, self._container(create=True) as store:
            for name in archive.namelist():
                info = archive.getinfo(name)
                digest = store.add_object(archive.read(name))
                files[name] = Member(digest, info.file_size, info.compress_type)
        return Snapshot(version, files, self.reader, {}, len(data), is_archive=True)

    def load(self, stored: StoredObject) -> Snapshot:
        if stored.tenant_id != self.tenant or not stored.manifest:
            raise StorageError("无效的书籍清单")
        files = {
            name: Member(digest, size, method)
            for name, digest, size, method in stored.manifest
        }
        if len(files) != len(stored.manifest) or "mimetype" not in files:
            raise StorageError("无效的文件清单")
        if stored.object_key.startswith("cas:") and identity(files) != stored.version:
            raise StorageError("版本清单校验失败")
        return Snapshot(
            stored.version,
            files,
            self.reader,
            {},
            stored.size_bytes,
            is_archive=not stored.object_key.startswith("cas:"),
        )

    def persist(self, snapshot: Snapshot) -> StoredObject:
        with self._container() as store:
            for path, data in snapshot.pending.items():
                if store.add_object(data) != snapshot.files[path].digest:
                    raise StorageError("写入对象校验失败")
        return StoredObject(
            self.tenant,
            snapshot.version,
            snapshot.size_bytes,
            "cas:" + snapshot.version,
            encode(snapshot.files),
        )
