"""Read-only search tool: exact matches in content paragraphs or source files."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..epub import inspect_book
from ..epub.container import open_snapshot
from ..epub.snapshot import Snapshot
from .common import MAX_SOURCE_BYTES, TEXT_EXTENSIONS, ToolError, decode_source_lines

MAX_SEARCH_HITS = 5000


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


def _search_content(
    data: Snapshot, args: SearchArgs, scanned: dict
) -> tuple[str, list[dict], int, bool]:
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
            scanned["skipped"].append(spine_index)
            continue
        path = chapter["path"][:512]
        for paragraph_num, text in enumerate(chapter["paragraphs"], 1):
            for start, end, context in _find_matches(
                text, args.query, args.context_chars
            ):
                if len(hits) >= MAX_SEARCH_HITS:
                    scanned["partial"] = spine_index
                    return book["version"], hits, skipped, True
                hits.append(
                    {
                        "spine_index": spine_index,
                        "path": path,
                        "paragraph": paragraph_num,
                        "start": start,
                        "end": end,
                        "original": args.query,
                        "context": context,
                    }
                )
        scanned["complete"].append(spine_index)
    return book["version"], hits, skipped, truncated


def _search_source(
    data: Snapshot, args: SearchArgs, scanned: dict
) -> tuple[str, list[dict], int, bool]:
    version = data.version
    hits: list[dict] = []
    skipped = 0
    with open_snapshot(data) as z:
        if args.path is not None:
            if args.path != "mimetype" and not args.path.lower().endswith(
                TEXT_EXTENSIONS
            ):
                raise ToolError("仅支持书内文本资源")
            if args.path not in z.namelist():
                raise ToolError("书内未找到该路径，请核对 list 返回值")
            if z.getinfo(args.path).file_size > MAX_SOURCE_BYTES:
                raise ToolError("资源超过 8 MiB")
            target_paths = [args.path]
        else:
            target_paths = [
                name
                for name in z.namelist()
                if name == "mimetype" or name.lower().endswith(TEXT_EXTENSIONS)
            ]

        for path in target_paths:
            if len(path) > 512 or z.getinfo(path).file_size > MAX_SOURCE_BYTES:
                skipped += 1
                scanned["skipped"].append(path[:512])
                continue
            try:
                lines = decode_source_lines(z.read(path))
            except ToolError:
                if args.path is not None:
                    raise
                skipped += 1
                scanned["skipped"].append(path[:512])
                continue
            for line_num, text in enumerate(lines, 1):
                for start, end, context in _find_matches(
                    text, args.query, args.context_chars
                ):
                    if len(hits) >= MAX_SEARCH_HITS:
                        scanned["partial"] = path
                        return version, hits, skipped, True
                    hits.append(
                        {
                            "path": path,
                            "line": line_num,
                            "column": start,
                            "end_column": end,
                            "original": args.query,
                            "context": context,
                        }
                    )
            scanned["complete"].append(path)
    return version, hits, skipped, False


def search(data: Snapshot, args: SearchArgs):
    """在正文或源码中精确检索，不支持正则。核对命中上下文后再预览替换。"""
    scanned = {"complete": [], "skipped": []}
    if args.scope == "source":
        version, hits, skipped, truncated = _search_source(data, args, scanned)
    else:
        version, hits, skipped, truncated = _search_content(data, args, scanned)
    end = args.offset + args.limit
    return {
        "version": version,
        "scope": args.scope,
        "scanned": scanned,
        "query": args.query,
        "offset": args.offset,
        "total": len(hits),
        "truncated": truncated,
        "skipped": skipped,
        "items": hits[args.offset : end],
        "next_offset": end if end < len(hits) else None,
    }
