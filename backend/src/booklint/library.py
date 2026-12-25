"""Opt-in book persistence. Tenant identity is never supplied by the client."""

import os
import zlib
from pathlib import Path
from typing import Annotated
from zipfile import BadZipFile

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from lxml.etree import XMLSyntaxError
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from .epub import LIMIT, inspect_book
from .patch import MAX_BATCH, Patch, PatchConflictError, apply_batch
from .storage import (
    DEFAULT_TENANT_ID,
    BookNotFoundError,
    FileStore,
    PostgresBookRepository,
    StorageError,
    VersionConflictError,
)
from .validation import validated
from .workspace import BookWorkspace

router = APIRouter(prefix="/api/books")


async def upload(request: Request) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > LIMIT:
            raise HTTPException(413, "文件超过 64 MiB")
        data.extend(chunk)
    return bytes(data)


def current_tenant() -> str:
    return DEFAULT_TENANT_ID


def workspace() -> BookWorkspace:
    root = os.getenv("BOOKLINT_ROOT")
    if not root:
        raise HTTPException(503, "未配置持久化工作区")
    try:
        password = (Path(root) / ".booklint-db").read_text()
    except OSError as exc:
        raise HTTPException(503, "工作区尚未初始化") from exc
    dsn = psycopg.conninfo.make_conninfo(
        host="db",
        dbname="booklint",
        user="booklint_app",
        password=password,
        connect_timeout=5,
    )
    return BookWorkspace(FileStore(Path(root)), PostgresBookRepository(dsn))


Tenant = Annotated[str, Depends(current_tenant)]
Space = Annotated[BookWorkspace, Depends(workspace)]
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


class Restore(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: Version
    version: Version


def guarded(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except BookNotFoundError as exc:
        raise HTTPException(404, "书籍或版本不存在") from exc
    except (PatchConflictError, VersionConflictError) as exc:
        raise HTTPException(409, str(exc)) from exc
    except (StorageError, OSError, psycopg.Error) as exc:
        raise HTTPException(503, "书库暂不可用或文件校验失败") from exc
    except (
        ValueError,
        BadZipFile,
        KeyError,
        XMLSyntaxError,
        OverflowError,
        AttributeError,
        RuntimeError,
        EOFError,
        zlib.error,
    ) as exc:
        raise HTTPException(422, "无法解析 EPUB 或安全应用修改") from exc


@router.post("")
async def create(request: Request, tenant: Tenant, space: Space):
    if request.headers.get("content-type") not in {
        "application/epub+zip",
        "application/octet-stream",
    }:
        raise HTTPException(415, "请直接上传 EPUB 二进制文件")
    data = await upload(request)
    book = await run_in_threadpool(guarded, space.import_book, tenant, data)
    return dict(
        book_id=book.book_id,
        title=book.title,
        current_version=book.current_version,
        original_version=book.original_version,
    )


@router.get("/{book_id}")
def inspect_version(
    book_id: str, tenant: Tenant, space: Space, version: Version | None = None
):
    loaded = guarded(space.load_book, tenant, book_id, version)
    return guarded(inspect_book, loaded.data)


@router.get("/{book_id}/versions")
def history(book_id: str, tenant: Tenant, space: Space):
    return [
        dict(
            version=v.version,
            parent_version=v.parent_version,
            kind=v.kind,
            size_bytes=v.size_bytes,
        )
        for v in guarded(space.list_versions, tenant, book_id)
    ]


@router.post("/{book_id}/preview")
def preview(book_id: str, batch: Batch, tenant: Tenant, space: Space):
    current = guarded(space.load_book, tenant, book_id)
    if current.version != batch.expected_version:
        raise HTTPException(409, "书籍版本已变化")
    result = guarded(apply_batch, current.data, batch.patches())
    return dict(base=current.version, paths=result.paths, changes=result.changes)


@router.post("/{book_id}/patches")
def commit(book_id: str, batch: Batch, tenant: Tenant, space: Space):
    saved, result = guarded(
        space.commit_batch, tenant, book_id, batch.expected_version, batch.patches()
    )
    return dict(
        base=saved.previous_version,
        version=saved.version_record.version,
        paths=result.paths,
        changes=result.changes,
    )


@router.post("/{book_id}/restore")
def restore(book_id: str, body: Restore, tenant: Tenant, space: Space):
    return {
        "version": guarded(
            space.restore, tenant, book_id, body.expected_version, body.version
        )
    }


@router.get("/{book_id}/download")
def download(
    book_id: str, tenant: Tenant, space: Space, version: Version | None = None
):
    target = guarded(space.load_book, tenant, book_id, version)
    if target.version == target.record.original_version:
        return Response(
            target.data,
            media_type="application/epub+zip",
            headers={
                "Content-Disposition": "attachment; filename=original.epub",
                "Cache-Control": "no-store",
            },
        )
    original = guarded(space.load_book, tenant, book_id, target.record.original_version)
    return guarded(validated, original.data, working_copy=target.data)
