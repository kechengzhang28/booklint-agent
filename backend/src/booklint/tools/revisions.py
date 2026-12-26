"""Version-bound tools. The caller owns both book selection and write permission."""

from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from hashlib import sha256
from itertools import zip_longest
from typing import Annotated, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from ..epub import inspect_book
from ..epub.container import open_container
from ..epub.deletion import DeletePatch
from ..epub.relocate import MAX_PREVIEW, MovePatch
from ..epub.snapshot import Snapshot
from ..patch import (
    MAX_BATCH,
    MAX_CREATE_CHARS,
    CreatePatch,
    Patch,
    SourcePatch,
    apply_batch,
)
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


class Replacement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    original: str = Field(
        min_length=1,
        max_length=4096,
        validation_alias=AliasChoices("original", "match"),
    )
    replacement: str = Field(max_length=4096)


class SourceEdit(Replacement):
    path: str = Field(min_length=1, max_length=512)
    line: int = Field(ge=1)
    column: int = Field(ge=0)


class Edit(Replacement):
    spine_index: int = Field(
        ge=1, validation_alias=AliasChoices("spine_index", "chapter")
    )
    paragraph: int = Field(ge=1)
    start: int = Field(ge=0)


class CreateFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    op: Literal["create"]
    path: str = Field(min_length=1, max_length=512)
    content: str = Field(min_length=1, max_length=MAX_CREATE_CHARS)


class MoveFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    op: Literal["move"]
    path: str = Field(min_length=1, max_length=512)
    destination: str = Field(min_length=1, max_length=512)


class DeleteFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    op: Literal["delete"]
    path: str = Field(min_length=1, max_length=512)


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: Version
    changes: list[Edit | SourceEdit | CreateFile | MoveFile | DeleteFile] = Field(
        min_length=1, max_length=MAX_BATCH
    )

    def patches(self):
        result = []
        for edit in self.changes:
            if isinstance(edit, DeleteFile):
                result.append(DeletePatch(self.expected_version, edit.path))
            elif isinstance(edit, MoveFile):
                result.append(
                    MovePatch(self.expected_version, edit.path, edit.destination)
                )
            elif isinstance(edit, CreateFile):
                result.append(
                    CreatePatch(self.expected_version, edit.path, edit.content)
                )
            elif isinstance(edit, SourceEdit):
                result.append(
                    SourcePatch(version=self.expected_version, **edit.model_dump())
                )
            else:
                result.append(
                    Patch(
                        version=self.expected_version,
                        chapter=edit.spine_index,
                        **edit.model_dump(exclude={"spine_index"}),
                    )
                )
        return result


def _describe(patch):
    if isinstance(patch, DeletePatch):
        return dict(op="delete", **asdict(patch))
    if isinstance(patch, MovePatch):
        return dict(op="move", **asdict(patch))
    if isinstance(patch, CreatePatch):
        return dict(op="create", **asdict(patch))
    if isinstance(patch, SourcePatch):
        return asdict(patch)
    return dict(asdict(patch), spine_index=patch.chapter)


def _preview(result):
    response = dict(paths=result.paths, changes=[_describe(p) for p in result.changes])
    if result.references is not None:
        refs = result.references
        response.update(
            reference_count=len(refs),
            references_truncated=len(refs) > MAX_PREVIEW,
            references=[asdict(r) for r in refs[:MAX_PREVIEW]],
        )
    return response


def edit(book: BookContext, args: Batch, *, approved: bool = False):
    """预览基于同一版本的正文、删除未被引用的文件（op=delete、path）、移动并更新引用（op=move、path、destination）、文件新增（op=create、path、content）或源码修改（源码使用 path、line、column、original、replacement）。确认写入由调用方单独授权。"""
    if approved:
        saved, result = book.space.commit_batch(
            book.tenant, book.book_id, args.expected_version, args.patches()
        )
        return dict(
            base=saved.previous_version,
            version=saved.version_record.version,
            **_preview(result),
        )
    current = book.load()
    if current.version != args.expected_version:
        raise VersionConflictError("书籍版本已变化")
    result = apply_batch(current.data, args.patches())
    return dict(
        base=current.version,
        **_preview(result),
    )


class DiffArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    view: Literal["all", "resource", "paragraph", "patch"] = "all"
    base: Version | None = None
    target: Version | None = None
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=50)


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


def _differences(left: bytes, right: bytes, view: str):
    if view in {"all", "resource"}:
        yield from _resource_changes(left, right)
    if view == "resource":
        return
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
    """比较书内两个版本的资源与正文，默认从原书到当前版本。"""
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
