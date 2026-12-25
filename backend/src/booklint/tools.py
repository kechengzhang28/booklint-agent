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


TEXT_EXTENSIONS = (
    ".xhtml",
    ".html",
    ".htm",
    ".opf",
    ".ncx",
    ".xml",
    ".css",
    ".svg",
    ".txt",
)
MAX_SOURCE_BYTES = 8 * 1024**2
MAX_SEARCH_HITS = 5000


def _decode_source_lines(raw: bytes) -> list[str]:
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        text = raw.decode(encoding)
    except UnicodeError as exc:
        raise ToolError("仅支持 UTF-8 或带 BOM 的 UTF-16 源码") from exc
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _read_source_lines(data: bytes, path: str) -> tuple[str, list[str]]:
    if not path.lower().endswith(TEXT_EXTENSIONS):
        raise ToolError("仅支持书内文本资源")
    with open_epub(data) as z:
        if path not in z.namelist():
            raise ToolError("书内未找到该路径，请核对 list 返回值")
        if z.getinfo(path).file_size > MAX_SOURCE_BYTES:
            raise ToolError("资源超过 8 MiB")
        raw = z.read(path)
    return sha256(data).hexdigest(), _decode_source_lines(raw)


def _find_matches(
    text: str, query: str, context_chars: int
) -> list[tuple[int, int, str]]:
    """Return non-overlapping (start, end, context) matches using Unicode offsets."""
    matches: list[tuple[int, int, str]] = []
    pos = 0
    step = len(query)
    while True:
        idx = text.find(query, pos)
        if idx < 0:
            break
        end = idx + step
        left = max(0, idx - context_chars)
        right = min(len(text), end + context_chars)
        matches.append((idx, end, text[left:right]))
        pos = end
    return matches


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
        version, lines = _read_source_lines(data, path)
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


class SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str = Field(
        min_length=1, max_length=256, description="精确搜索文本（区分大小写）"
    )
    scope: Literal["content", "source"] = Field(
        default="content", description="搜索正文段落或书内文本源码"
    )
    spine_index: int | None = Field(
        default=None, ge=1, description="限定正文阅读序号，仅 content 范围可用"
    )
    path: str | None = Field(
        default=None,
        min_length=1,
        max_length=512,
        description="限定 EPUB 内部文本文件路径，仅 source 范围可用",
    )
    context_chars: int = Field(
        default=20, ge=0, le=100, description="命中前后各保留的上下文字符数"
    )
    offset: int = Field(default=0, ge=0, description="跳过的命中数，从 0 开始")
    limit: int = Field(default=20, ge=1, le=50, description="单页命中上限")

    @model_validator(mode="after")
    def validate_scope(self):
        if self.scope == "content" and self.path is not None:
            raise ValueError("content 范围不支持 path 参数")
        if self.scope == "source" and self.spine_index is not None:
            raise ValueError("source 范围不支持 spine_index 参数")
        return self


def _search_content(data: bytes, args: SearchArgs) -> tuple[str, list[dict], int, bool]:
    book = inspect_book(data)
    chapters = book["chapters"]
    if args.spine_index is not None:
        if args.spine_index > len(chapters):
            raise ToolError("阅读序号超出范围")
        target = chapters[args.spine_index - 1]
        if target.get("warning"):
            raise ToolError(target["warning"])
        targets = [(args.spine_index, target)]
    else:
        targets = list(enumerate(chapters, 1))

    hits: list[dict] = []
    skipped = 0
    truncated = False
    for spine_index, chapter in targets:
        if chapter.get("warning"):
            skipped += 1
            continue
        path = chapter["path"][:512]
        for paragraph_num, text in enumerate(chapter["paragraphs"], 1):
            for start, end, context in _find_matches(
                text, args.query, args.context_chars
            ):
                if len(hits) >= MAX_SEARCH_HITS:
                    return book["version"], hits, skipped, True
                hits.append(
                    {
                        "spine_index": spine_index,
                        "path": path,
                        "paragraph": paragraph_num,
                        "start": start,
                        "end": end,
                        "match": args.query,
                        "context": context,
                    }
                )
    return book["version"], hits, skipped, truncated


def _search_source(data: bytes, args: SearchArgs) -> tuple[str, list[dict], int, bool]:
    version = sha256(data).hexdigest()
    hits: list[dict] = []
    skipped = 0
    with open_epub(data) as z:
        if args.path is not None:
            if not args.path.lower().endswith(TEXT_EXTENSIONS):
                raise ToolError("仅支持书内文本资源")
            if args.path not in z.namelist():
                raise ToolError("书内未找到该路径，请核对 list 返回值")
            if z.getinfo(args.path).file_size > MAX_SOURCE_BYTES:
                raise ToolError("资源超过 8 MiB")
            target_paths = [args.path]
        else:
            target_paths = [
                name for name in z.namelist() if name.lower().endswith(TEXT_EXTENSIONS)
            ]

        for path in target_paths:
            if z.getinfo(path).file_size > MAX_SOURCE_BYTES:
                skipped += 1
                continue
            try:
                lines = _decode_source_lines(z.read(path))
            except ToolError:
                if args.path is not None:
                    raise
                skipped += 1
                continue
            for line_num, text in enumerate(lines, 1):
                for start, end, context in _find_matches(
                    text, args.query, args.context_chars
                ):
                    if len(hits) >= MAX_SEARCH_HITS:
                        return version, hits, skipped, True
                    hits.append(
                        {
                            "path": path[:512],
                            "line": line_num,
                            "column": start,
                            "end_column": end,
                            "match": args.query,
                            "context": context,
                        }
                    )
    return version, hits, skipped, False


def search(data: bytes, args: SearchArgs):
    """按精确文本搜索正文段落或书内文本源码，返回可用 read 复现的命中位置。"""
    if args.scope == "source":
        version, hits, skipped, truncated = _search_source(data, args)
    else:
        version, hits, skipped, truncated = _search_content(data, args)
    end = args.offset + args.limit
    return {
        "version": version,
        "scope": args.scope,
        "query": args.query,
        "offset": args.offset,
        "total": len(hits),
        "truncated": truncated,
        "skipped": skipped,
        "items": hits[args.offset : end],
        "next_offset": end if end < len(hits) else None,
    }


TOOLS = {
    "inspect": (InspectArgs, inspect),
    "list": (ListArgs, list_entries),
    "read": (ReadArgs, read),
    "search": (SearchArgs, search),
}


def run_tool(data, name, args):
    _, fn = TOOLS[name]
    start = perf_counter()
    result = fn(data, args)
    return {"result": result, "duration_ms": round((perf_counter() - start) * 1000, 2)}
