"""Version-bound tools. The caller owns both book selection and write permission."""

from dataclasses import asdict, dataclass
from typing import Annotated, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from ..epub.deletion import DeletePatch
from ..epub.relocate import MAX_PREVIEW, MovePatch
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


def edit(book: BookContext, args: Batch):
    """预览基于同一版本的正文、删除未被引用的文件（op=delete、path）、移动并更新引用（op=move、path、destination）、文件新增（op=create、path、content）或源码修改（源码使用 path、line、column、original、replacement）。确认写入由调用方单独授权。"""
    return preview_batch(book.load(), args)


def preview_batch(current, args: Batch):
    if current.version != args.expected_version:
        raise VersionConflictError("书籍版本已变化")
    result = apply_batch(current.data, args.patches())
    return dict(
        base=current.version,
        **_preview(result),
    )


def commit_edits(book: BookContext, args: Batch):
    """Write through the explicit commit route only. Never register as a tool."""
    saved, result = book.space.commit_batch(
        book.tenant, book.book_id, args.expected_version, args.patches()
    )
    return dict(
        base=saved.previous_version,
        version=saved.version_record.version,
        **_preview(result),
    )
