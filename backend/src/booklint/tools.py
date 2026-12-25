"""Read-only tool registry. Callers supply the book separately from model arguments."""

from time import perf_counter

from pydantic import BaseModel, ConfigDict

from .epub import inspect_book


class InspectArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def inspect(data: bytes, _args: InspectArgs):
    """概览书籍元数据、资源与正文规模，定位未读取的条目。"""
    book = inspect_book(data)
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
        "size_bytes": len(data),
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


TOOLS = {"inspect": (InspectArgs, inspect)}


def run_tool(data, name, args):
    _, fn = TOOLS[name]
    start = perf_counter()
    result = fn(data, args)
    return {"result": result, "duration_ms": round((perf_counter() - start) * 1000, 2)}
