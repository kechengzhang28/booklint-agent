"""Read-only tool registry. Callers supply the book separately from model arguments."""

from hashlib import sha256
from time import perf_counter
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .epub import inspect_book, open_epub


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


class ListArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    view: Literal["spine", "resources", "exceptions"] = Field(
        default="spine", description="阅读顺序、OPF 资源或未读取条目"
    )
    offset: int = Field(default=0, ge=0, description="跳过的条目数，从 0 开始")
    limit: int = Field(default=20, ge=1, le=50, description="单页条目上限")


def list_entries(data: bytes, args: ListArgs):
    """分页列出阅读顺序、资源清单或读取异常，不返回正文。"""
    book = inspect_book(data, resources_only=args.view == "resources")
    if args.view == "resources":
        items = book["items"]
    else:
        items = []
        for index, ch in enumerate(book["chapters"], 1):
            reason = ch.get("reason")
            if args.view == "exceptions" and not reason:
                continue
            items.append(
                {
                    "spine_index": index,
                    "title": ch["title"][:128],
                    "path": ch["path"][:512],
                    "paragraphs": None if reason else len(ch["paragraphs"]),
                    "reason": reason,
                }
            )
    end = args.offset + args.limit
    return {
        "version": book["version"],
        "view": args.view,
        "offset": args.offset,
        "total": len(items),
        "items": items[args.offset : end],
        "next_offset": end if end < len(items) else None,
    }


class ToolError(ValueError):
    """Expected read failures safe to report to callers."""


class ReadArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    spine_index: int | None = Field(
        default=None, ge=1, description="正文阅读序号，从 1 开始，与 path 二选一"
    )
    path: str | None = Field(
        default=None, min_length=1, max_length=512, description="EPUB 内部文本文件路径"
    )
    start: int = Field(default=1, ge=1, description="起始段落或源码行号，从 1 开始")
    limit: int = Field(default=10, ge=1, le=100, description="最多返回的段落数或行数")
    column: int = Field(default=0, ge=0, description="首段或首行的字符偏移，从 0 开始")
    max_chars: int = Field(
        default=4000, ge=1, le=12000, description="单次正文或源码字符上限"
    )

    @model_validator(mode="after")
    def target(self):
        if (self.path is None) == (self.spine_index is None):
            raise ValueError("请指定 spine_index 或 path 其中之一")
        return self


def read(data: bytes, args: ReadArgs):
    """按阅读序号读取正文段落，或按书内路径读取文本源码。"""
    if args.path is not None:
        path = args.path
        if not path.lower().endswith(
            (".xhtml", ".html", ".htm", ".opf", ".ncx", ".xml", ".css", ".svg", ".txt")
        ):
            raise ToolError("仅支持书内文本资源")
        with open_epub(data) as z:
            if path not in z.namelist():
                raise ToolError("书内未找到该路径，请核对 list 返回值")
            if z.getinfo(path).file_size > 8 * 1024**2:
                raise ToolError("资源超过 8 MiB")
            raw = z.read(path)
        try:
            text = raw.decode(
                "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
            )
        except UnicodeError as exc:
            raise ToolError("仅支持 UTF-8 或带 BOM 的 UTF-16 源码") from exc
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        version = sha256(data).hexdigest()
        unit = "line"
    else:
        book = inspect_book(data)
        version = book["version"]
        if args.spine_index > len(book["chapters"]):
            raise ToolError("阅读序号超出范围")
        ch = book["chapters"][args.spine_index - 1]
        if ch.get("warning"):
            raise ToolError(ch["warning"])
        path = ch["path"]
        lines = ch["paragraphs"]
        unit = "paragraph"
    if args.start > max(1, len(lines)) or args.column > len(
        lines[args.start - 1] if lines else ""
    ):
        raise ToolError("起始位置超出范围")
    items = []
    number, column, budget = args.start, args.column, args.max_chars
    while number <= len(lines) and len(items) < args.limit and budget:
        line = lines[number - 1]
        value = line[column : column + budget]
        items.append({"number": number, "column": column, "text": value})
        budget -= len(value)
        column += len(value)
        if column == len(line):
            number += 1
            column = 0
    cursor = {"start": number, "column": column} if number <= len(lines) else None
    return {
        "version": version,
        "path": path[:512],
        "unit": unit,
        "total": len(lines),
        "items": items,
        "next": cursor,
    }


TOOLS = {
    "inspect": (InspectArgs, inspect),
    "read": (ReadArgs, read),
    "list": (ListArgs, list_entries),
}


def run_tool(data, name, args):
    _, fn = TOOLS[name]
    start = perf_counter()
    result = fn(data, args)
    return {"result": result, "duration_ms": round((perf_counter() - start) * 1000, 2)}
