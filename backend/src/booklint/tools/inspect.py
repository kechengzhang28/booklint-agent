"""Read-only inspect tool: book metadata, resource counts, and spine exceptions."""

from pydantic import BaseModel, ConfigDict

from ..epub import inspect_book
from ..epub.snapshot import Snapshot


class InspectArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def inspect(data: bytes, _args: InspectArgs):
    """首次读书时查看版本、统计与解析状态。正文用 read，结构异常先用 list。"""
    book = inspect_book(data, tolerant=True)
    if book.get("status") == "container_only":
        return book
    chapters = book.pop("chapters")
    exceptions = [
        {"spine_index": i, "path": ch["path"][:256], "reason": ch["reason"]}
        for i, ch in enumerate(chapters, 1)
        if "reason" in ch
    ]
    skipped = sum(e["reason"] == "unsupported_type" for e in exceptions)
    for key in ("title", "author", "language", "epub_version", "opf"):
        if book[key]:
            book[key] = book[key][:256]
    return {
        **book,
        "size_bytes": data.size_bytes if isinstance(data, Snapshot) else len(data),
        "size_kind": "uncompressed"
        if isinstance(data, Snapshot) and not data.is_archive
        else "archive",
        "status": "partial" if exceptions else "ready",
        "spine": {
            "total": len(chapters),
            "readable": len(chapters) - len(exceptions),
            "failed": len(exceptions) - skipped,
            "skipped": skipped,
        },
        "paragraphs": sum(len(c["paragraphs"]) for c in chapters),
        "characters": sum(len(p) for c in chapters for p in c["paragraphs"]),
        "exceptions": exceptions[:5],
        "more_exceptions": len(exceptions) > 5,
    }
