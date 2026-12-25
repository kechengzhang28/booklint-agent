"""Version-bound tools. The caller owns both book selection and write permission."""

from dataclasses import dataclass
from hashlib import sha256
from itertools import zip_longest
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from ..epub import inspect_book, open_epub
from ..patch import MAX_BATCH, Patch, apply_batch
from ..storage import VersionConflictError
from ..workspace import BookWorkspace
from .common import ToolError


@dataclass(frozen=True)
class BookContext:
    space: BookWorkspace
    tenant: str
    book_id: str

    def load(self, version: str | None = None):
        return self.space.load_book(self.tenant, self.book_id, version)


Version = Annotated[str, Field(pattern="^[a-f0-9]{64}$")]


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    chapter: int = Field(ge=1)
    paragraph: int = Field(ge=1)
    start: int = Field(ge=0)
    original: str = Field(min_length=1, max_length=4096)
    replacement: str = Field(max_length=4096)


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: Version
    changes: list[Edit] = Field(min_length=1, max_length=MAX_BATCH)

    def patches(self):
        return [
            Patch(version=self.expected_version, **edit.model_dump())
            for edit in self.changes
        ]


def edit(book: BookContext, args: Batch, *, approved: bool = False):
    """预览基于同一版本的正文修改。确认写入由调用方单独授权。"""
    if approved:
        saved, result = book.space.commit_batch(
            book.tenant, book.book_id, args.expected_version, args.patches()
        )
        return dict(
            base=saved.previous_version,
            version=saved.version_record.version,
            paths=result.paths,
            changes=result.changes,
        )
    current = book.load()
    if current.version != args.expected_version:
        raise VersionConflictError("书籍版本已变化")
    result = apply_batch(current.data, args.patches())
    return dict(base=current.version, paths=result.paths, changes=result.changes)


class DiffArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    base: Version | None = None
    target: Version | None = None
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=50)


def _resources(data: bytes):
    with open_epub(data) as archive:
        return {
            name: sha256(archive.read(name)).digest() for name in archive.namelist()
        }


def _excerpt(before: str, after: str):
    start = 0
    while start < min(len(before), len(after)) and before[start] == after[start]:
        start += 1
    end = 0
    while (
        end < min(len(before), len(after)) - start
        and before[-1 - end] == after[-1 - end]
    ):
        end += 1
    old = before[start : len(before) - end]
    new = after[start : len(after) - end]
    return dict(
        start=start,
        original=old[:256],
        replacement=new[:256],
        original_length=len(old),
        replacement_length=len(new),
        truncated=max(len(old), len(new)) > 256,
    )


def _differences(left: bytes, right: bytes):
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
    first = inspect_book(left)["chapters"]
    second = inspect_book(right)["chapters"]
    for chapter, (a, c) in enumerate(zip(first, second, strict=True), 1):
        if a.get("warning") or c.get("warning") or a["path"] != c["path"]:
            raise ToolError("章节不完整或阅读顺序不同，无法可靠比较正文")
        for paragraph, (before, after) in enumerate(
            zip_longest(a["paragraphs"], c["paragraphs"], fillvalue=""), 1
        ):
            if before != after:
                yield dict(
                    kind="paragraph",
                    path=a["path"],
                    chapter=chapter,
                    paragraph=paragraph,
                    **_excerpt(before, after),
                )


def diff(book: BookContext, args: DiffArgs):
    """比较书内两个版本的资源与正文，默认从原书到当前版本。"""
    target = book.load(args.target)
    base = book.load(args.base or target.record.original_version)
    items = []
    total = 0
    if base.version != target.version:
        for item in _differences(base.data, target.data):
            if args.offset <= total < args.offset + args.limit:
                items.append(item)
            total += 1
    end = args.offset + len(items)
    return dict(
        base=base.version,
        target=target.version,
        offset=args.offset,
        total=total,
        items=items,
        next_offset=end if end < total else None,
    )
