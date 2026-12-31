"""Resolve model-provided quotes within one immutable paragraph or source line."""

from dataclasses import dataclass, field
from functools import cached_property
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from ..epub import inspect_book
from ..epub.container import open_snapshot
from ..patch import MAX_BATCH, MAX_CREATE_CHARS
from .common import ToolError, read_source_lines
from .revisions import Batch, Version

MAX_CANDIDATES = 5
CONTEXT = 24
PathArg = Annotated[
    str,
    Field(
        min_length=1,
        max_length=512,
        description="list 返回的完整书内路径，使用实际文件名。",
    ),
]


class StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Preview[T](StrictArgs):
    expected_version: Version = Field(
        description="复制最近读取的 version。版本变化时先重新定位。"
    )
    changes: list[T] = Field(
        min_length=1,
        max_length=MAX_BATCH,
        description="同一版本上的修改，整批验证，失败时全部不生效。",
    )


class Quote(StrictArgs):
    original: str = Field(
        min_length=1,
        max_length=4096,
        description="精确原文。重复时可扩大到包含上下文的唯一片段。",
    )
    replacement: str = Field(
        max_length=4096, description="替换整个 original 的文本。空串表示删除片段。"
    )


class TextQuote(Quote):
    spine_index: int = Field(ge=1, description="阅读顺序编号，从 1 开始。")
    paragraph: int = Field(ge=1, description="章节内段落号，从 1 开始。")
    start: int | None = Field(
        None, ge=0, description="通常省略。歧义时从候选复制段内码点偏移，从 0 开始。"
    )


class SourceQuote(Quote):
    path: PathArg
    line: int = Field(ge=1, description="源码行号，从 1 开始。只替换单行片段。")
    column: int | None = Field(
        None, ge=0, description="通常省略。歧义时复制候选的行内码点偏移，从 0 开始。"
    )


class Delete(StrictArgs):
    path: PathArg


class Create(StrictArgs):
    path: str = Field(
        min_length=1, max_length=512, description="要新增的书内路径，不能覆盖现有文件。"
    )
    content: str = Field(
        min_length=1,
        max_length=MAX_CREATE_CHARS,
        description="新文件的完整 UTF-8 文本。",
    )


class Move(StrictArgs):
    path: PathArg
    destination: str = Field(
        min_length=1, max_length=512, description="未占用的目标路径，扩展名保持不变。"
    )


@dataclass
class AgentInputError(Exception):
    code: str
    message: str
    next_step: str
    index: int | None = None
    details: dict = field(default_factory=dict)


def locate(text, change, key, index):
    quote = change.original
    explicit = getattr(change, key)
    if explicit is not None:
        if text[explicit : explicit + len(quote)] != quote:
            raise AgentInputError(
                "offset_mismatch",
                "指定偏移与原文不符",
                "用 read 核对原文，或省略偏移重试。",
                index,
            )
        return explicit
    positions = []
    start = 0
    while len(positions) <= MAX_CANDIDATES:
        pos = text.find(quote, start)
        if pos < 0:
            break
        positions.append(pos)
        start = (
            pos + 1
        )  # Include overlapping matches, e.g. two occurrences of aa in aaa.
    if not positions:
        raise AgentInputError(
            "anchor_not_found",
            "指定范围内找不到原文",
            "用 search 重新定位行或段落，并核对空白和标点。",
            index,
        )
    if len(positions) == 1:
        return positions[0]
    candidates = [
        {
            key: pos,
            "before": text[max(0, pos - CONTEXT) : pos],
            "after": text[pos + len(quote) : pos + len(quote) + CONTEXT],
        }
        for pos in positions[:MAX_CANDIDATES]
    ]
    raise AgentInputError(
        "anchor_ambiguous",
        "原文在指定范围内多次出现",
        f"核对上下文，复制候选的 {key} 或扩大原文范围。",
        index,
        {"candidates": candidates, "truncated": len(positions) > MAX_CANDIDATES},
    )


class Resolver:
    def __init__(self, data):
        self.snapshot = data
        self.ranges = {}
        self.paths = set()
        self.destinations = set()
        self.last_path = None
        self.lines = []

    @cached_property
    def chapters(self):
        return inspect_book(self.snapshot)["chapters"]

    def scope(self, item, index):
        if isinstance(item, TextQuote):
            if item.spine_index <= len(self.chapters):
                chapter = self.chapters[item.spine_index - 1]
                if item.paragraph <= len(chapter["paragraphs"]):
                    return (
                        (item.spine_index, item.paragraph),
                        chapter["paragraphs"][item.paragraph - 1],
                        "start",
                    )
        else:
            if (
                "\n" in item.original + item.replacement
                or "\r" in item.original + item.replacement
            ):
                raise AgentInputError(
                    "multiline_source", "源码修改不能跨行", "按行拆分修改。", index
                )
            if self.last_path != item.path:
                try:
                    _, self.lines = read_source_lines(self.snapshot, item.path)
                except ToolError as exc:
                    raise AgentInputError(
                        "invalid_scope", str(exc), "用 list 核对文件路径与类型。", index
                    ) from exc
                self.last_path = item.path
            if item.line <= len(self.lines):
                return (item.path, item.line), self.lines[item.line - 1], "column"
        raise AgentInputError(
            "invalid_scope",
            "目标行或段落不存在或不可读",
            "用 list 和 read 核对目标。",
            index,
        )

    @cached_property
    def files(self):
        with open_snapshot(self.snapshot) as archive:
            return set(archive.namelist())

    def file_change(self, item, index):
        if item.path in self.paths:
            raise AgentInputError(
                "duplicate_path", "批次中重复指定文件", "合并同一路径的操作。", index
            )
        self.paths.add(item.path)
        if not isinstance(item, Create) and item.path not in self.files:
            raise AgentInputError(
                "invalid_scope", "源文件不存在", "用 list 核对来源。", index
            )
        if isinstance(item, Delete):
            return {"op": "delete", "path": item.path}
        target = item.path if isinstance(item, Create) else item.destination
        if target in self.files or target in self.destinations:
            raise AgentInputError(
                "path_conflict", "目标已存在", "用 list 选择未占用的目标路径。", index
            )
        self.destinations.add(target)
        return item.model_dump() | {
            "op": "create" if isinstance(item, Create) else "move"
        }

    def resolve(self, item, index):
        if item.original == item.replacement:
            raise AgentInputError(
                "no_change",
                "原文和替换文本相同",
                "修改 replacement 或移除此项。",
                index,
            )
        scope, text, key = self.scope(item, index)
        start = locate(text, item, key, index)
        end = start + len(item.original)
        ranges = self.ranges.setdefault(scope, [])
        for left, right, other in ranges:
            if start < right and left < end:
                raise AgentInputError(
                    "overlap",
                    "修改范围重叠",
                    "合并重叠项，再重试整批。",
                    index,
                    {"conflicts_with": other},
                )
        ranges.append((start, end, index))
        return item.model_dump() | {key: start}


def resolve_batch(current, args):
    resolver = Resolver(current.snapshot)
    changes = []
    for index, item in enumerate(args.changes):
        if isinstance(item, Quote):
            changes.append(resolver.resolve(item, index))
        else:
            changes.append(resolver.file_change(item, index))
    return Batch(expected_version=args.expected_version, changes=changes)
