"""Read-only, version-pinned resource and paragraph comparison."""

from difflib import SequenceMatcher
from hashlib import sha256
from itertools import zip_longest
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..epub import inspect_book
from ..epub.container import open_container
from ..epub.snapshot import Snapshot
from .common import ToolError, read_source_lines
from .revisions import BookContext, Version


class DiffArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    view: Literal["all", "resource", "paragraph", "patch", "source"] = Field(
        default="all",
        description="all 汇总，resource 比较文件，paragraph 比较段落，patch 比较片段，source 比较源码。",
    )
    base: Version | None = Field(None, description="基准版本，默认原书。")
    target: Version | None = Field(None, description="目标版本，默认当前工作版。")
    offset: int = Field(default=0, ge=0, description="跳过条数，从 0 开始。")
    limit: int = Field(default=20, ge=1, le=50, description="单页条数。")


def _resources(data: bytes):
    if isinstance(data, Snapshot):
        return {name: bytes.fromhex(item.digest) for name, item in data.files.items()}
    with open_container(data) as archive:
        return {
            name: sha256(archive.read(name)).digest() for name in archive.namelist()
        }


def _bounds(before: str, after: str):
    start = 0
    while start < min(len(before), len(after)) and before[start] == after[start]:
        start += 1
    end = 0
    while (
        end < min(len(before), len(after)) - start
        and before[-1 - end] == after[-1 - end]
    ):
        end += 1
    return start, before[start : len(before) - end], after[start : len(after) - end]


def _excerpt(start: int, old: str, new: str):
    return dict(
        start=start,
        original=old[:256],
        replacement=new[:256],
        original_length=len(old),
        replacement_length=len(new),
        truncated=max(len(old), len(new)) > 256,
    )


def _resource_changes(left: bytes, right: bytes):
    old = _resources(left)
    new = _resources(right)
    for path in sorted(old.keys() | new.keys()):
        if old.get(path) != new.get(path):
            status = (
                "added"
                if path not in old
                else "removed"
                if path not in new
                else "modified"
            )
            yield dict(kind="resource", path=path, status=status)


# Bound repeated-character matching after trimming common edges.
MAX_MATCH_PRODUCT = 1_000_000


def _spans(before: str, after: str, view: str):
    start, old, new = _bounds(before, after)
    if view != "patch":
        yield _excerpt(start, old, new)
        return
    if not old or not new or len(old) * len(new) > MAX_MATCH_PRODUCT:
        yield dict(
            **_excerpt(start, old, new), target_start=start, coarse=bool(old and new)
        )
        return
    matcher = SequenceMatcher(None, old, new, autojunk=False)
    for op, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if op != "equal":
            yield dict(
                **_excerpt(
                    start + old_start, old[old_start:old_end], new[new_start:new_end]
                ),
                target_start=start + new_start,
                coarse=False,
            )


SOURCE_CHUNK = 512


def _line_pairs(before, after):
    # Align insertions when affordable. Large files still get a bounded linear pass.
    if len(before) * len(after) > MAX_MATCH_PRODUCT:
        yield from enumerate(zip_longest(before, after), 1)
        return
    for op, a, b, c, d in SequenceMatcher(
        None, before, after, autojunk=False
    ).get_opcodes():
        if op == "equal":
            continue
        if (
            op == "replace"
            and a == c == 0
            and d > b
            and after[0].startswith("<?xml")
            and not before[0].startswith("<?xml")
        ):
            yield 1, (None, after[0])
            c += 1
        for i, pair in enumerate(zip_longest(before[a:b], after[c:d])):
            yield (a if pair[0] is not None else c) + i + 1, pair


def _source_changes(left, right):
    for resource in _resource_changes(left, right):
        path = resource["path"]
        status = resource["status"]
        try:
            before = [] if status == "added" else read_source_lines(left, path)[1]
            after = [] if status == "removed" else read_source_lines(right, path)[1]
        except ToolError as exc:
            yield {**resource, "warning": str(exc)}
            continue
        found = False
        for line, (old, new) in _line_pairs(before, after):
            if old == new:
                continue
            found = True
            start, removed, added = _bounds(old or "", new or "")
            for index in range(0, max(len(removed), len(added), 1), SOURCE_CHUNK):
                yield dict(
                    kind="source",
                    path=path,
                    line=line,
                    start=start + index,
                    original=removed[index : index + SOURCE_CHUNK],
                    replacement=added[index : index + SOURCE_CHUNK],
                    context=(old or "")[max(0, start - 36) : start]
                    if not index
                    else "",
                    status=status,
                )
        if not found:
            yield {**resource, "warning": "文本相同，文件字节或资源状态已变化"}


def _differences(left: bytes, right: bytes, view: str):
    if view == "source":
        yield from _source_changes(left, right)
        return
    if view in {"all", "resource"}:
        yield from _resource_changes(left, right)
    if view == "resource":
        return
    yield from _paragraph_changes(left, right, view)


def _paragraph_changes(left, right, view):
    first = inspect_book(left, tolerant=True)
    second = inspect_book(right, tolerant=True)
    if any(report.get("status") == "container_only" for report in (first, second)):
        if view == "all":
            return
        raise ToolError("版本缺少阅读顺序，请使用 resource 视图")
    first, second = first["chapters"], second["chapters"]
    if view == "all" and (
        len(first) != len(second)
        or any(x["path"] != y["path"] for x, y in zip(first, second, strict=True))
    ):
        return
    if len(first) != len(second):
        raise ToolError("阅读顺序长度不同，请使用 resource 视图")
    for chapter, (a, c) in enumerate(zip(first, second, strict=True), 1):
        if a.get("warning") or c.get("warning") or a["path"] != c["path"]:
            raise ToolError("章节不完整或阅读顺序不同，无法可靠比较正文")
        for paragraph, (before, after) in enumerate(
            zip_longest(a["paragraphs"], c["paragraphs"], fillvalue=""), 1
        ):
            if before != after:
                for span in _spans(before, after, view):
                    yield dict(
                        kind="patch" if view == "patch" else "paragraph",
                        path=a["path"],
                        spine_index=chapter,
                        chapter=chapter,
                        paragraph=paragraph,
                        **span,
                    )


def diff(book: BookContext, args: DiffArgs):
    """比较两个已有版本，默认原书与当前版。未提交的修改看预览，路径变化用 resource。"""
    target = book.load(args.target)
    base = book.load(args.base or target.record.original_version)
    items = []
    total = 0
    if base.version != target.version:
        for item in _differences(base.data, target.data, args.view):
            if args.offset <= total < args.offset + args.limit:
                items.append(item)
            total += 1
    end = args.offset + len(items)
    return dict(
        base=base.version,
        target=target.version,
        view=args.view,
        offset=args.offset,
        total=total,
        items=items,
        next_offset=end if end < total else None,
    )
