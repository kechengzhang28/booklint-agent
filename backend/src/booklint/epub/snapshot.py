"""Immutable ZIP members plus an uncommitted overlay; never extract paths to disk."""

import json
from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo


@dataclass(frozen=True)
class Member:
    digest: str
    size: int
    compression: int


type Manifest = dict[str, Member]
type Reader = Callable[[str], bytes]


def encode(files: Manifest) -> list[list]:
    # A JSON array retains the ZIP order even after a JSONB round trip.
    return [[name, e.digest, e.size, e.compression] for name, e in files.items()]


def identity(files: Manifest) -> str:
    return sha256(json.dumps(encode(files), separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class Archive:
    snapshot: "Snapshot"
    fetch: Reader

    def namelist(self):
        return list(self.snapshot.files)

    def getinfo(self, path):
        item = self.snapshot.files[path]
        info = ZipInfo(path)
        info.file_size = item.size
        info.compress_type = item.compression
        return info

    def read(self, path):
        if path in self.snapshot.pending:
            return self.snapshot.pending[path]
        return self.fetch(self.snapshot.files[path].digest)


@dataclass(frozen=True)
class Snapshot:
    version: str
    files: Manifest
    reader: Callable[[], AbstractContextManager[Reader]]
    pending: dict[str, bytes]
    size_bytes: int
    is_archive: bool = False

    @contextmanager
    def open(self):
        with self.reader() as fetch:
            yield Archive(self, fetch)

    def revised(
        self, updates: dict[str, bytes], *, additions: dict[str, bytes] | None = None
    ):
        files = self.files.copy()
        for path, data in updates.items():
            files[path] = Member(
                sha256(data).hexdigest(), len(data), files[path].compression
            )
        additions = additions or {}
        for path, data in additions.items():
            if path in files:
                raise ValueError("禁止覆盖已有文件")
            member = Member(
                sha256(data).hexdigest(),
                len(data),
                ZIP_STORED if path == "mimetype" else ZIP_DEFLATED,
            )
            if path == "mimetype":
                files = {path: member, **files}
            else:
                files[path] = member
        return Snapshot(
            identity(files),
            files,
            self.reader,
            self.pending | updates | additions,
            sum(m.size for m in files.values()),
        )

    def without(self, paths: set[str]):
        # Keep stored objects reachable through prior versions and other books.
        files = {path: entry for path, entry in self.files.items() if path not in paths}
        pending = {
            path: data for path, data in self.pending.items() if path not in paths
        }
        return Snapshot(
            identity(files),
            files,
            self.reader,
            pending,
            sum(item.size for item in files.values()),
        )

    def moved(self, moves: dict[str, str]):
        if not moves.keys() <= self.files.keys() or moves.keys() & set(moves.values()):
            raise ValueError("移动来源或目标冲突")
        files = {moves.get(path, path): item for path, item in self.files.items()}
        if len(files) != len(self.files):
            raise ValueError("禁止覆盖已有文件")
        pending = {moves.get(path, path): data for path, data in self.pending.items()}
        return Snapshot(identity(files), files, self.reader, pending, self.size_bytes)

    def pack(self) -> bytes:
        output = BytesIO()
        with self.open() as source, ZipFile(output, "w") as dest:
            for path in ["mimetype", *(p for p in self.files if p != "mimetype")]:
                info = source.getinfo(path)
                if path == "mimetype":
                    info.compress_type = ZIP_STORED
                dest.writestr(info, source.read(path))
        from .container import LIMIT

        if output.tell() > LIMIT:
            raise ValueError("生成的 EPUB 超过 64 MiB")
        return output.getvalue()


def version_of(data: bytes | Snapshot) -> str:
    return data.version if isinstance(data, Snapshot) else sha256(data).hexdigest()


def packed(data: bytes | Snapshot) -> bytes:
    return data.pack() if isinstance(data, Snapshot) else data
