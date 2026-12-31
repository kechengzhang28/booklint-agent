"""Memory-backed original snapshot for kernel tests."""

from contextlib import nullcontext
from hashlib import sha256

from booklint.epub.container import open_container
from booklint.epub.snapshot import Member, Snapshot


def snapshot(data: bytes) -> Snapshot:
    objects = {}
    files = {}
    with open_container(data) as archive:
        for item in archive.infolist():
            raw = archive.read(item)
            digest = sha256(raw).hexdigest()
            objects[digest] = raw
            files[item.filename] = Member(digest, len(raw), item.compress_type)
    return Snapshot(
        sha256(data).hexdigest(),
        files,
        lambda: nullcontext(objects.__getitem__),
        {},
        len(data),
        is_archive=True,
    )
