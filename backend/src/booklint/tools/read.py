"""Read-only read tool: paginated paragraphs by spine index or lines by path."""

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..epub import inspect_book
from ..epub.snapshot import Snapshot
from .common import ToolError, read_source_lines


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


def read(data: Snapshot, args: ReadArgs):
    """按阅读序号读正文或按路径读源码，二选一。定位未知时先 search。"""
    if args.path is not None:
        path = args.path
        version, lines = read_source_lines(data, path)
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
