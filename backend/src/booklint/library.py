"""Opt-in book persistence. Tenant identity is never supplied by the client."""

import os
import zlib
from hashlib import sha256
from pathlib import Path
from typing import Annotated
from zipfile import BadZipFile

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from lxml.etree import XMLSyntaxError
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from .epub import LIMIT
from .epub.inspector import StructureError
from .storage import (
    DEFAULT_TENANT_ID,
    BookNotFoundError,
    FileStore,
    PostgresBookRepository,
    StorageError,
    VersionConflictError,
)
from .tools import ToolError
from .tools.comparison import DiffArgs, diff
from .tools.inspect import InspectArgs, inspect
from .tools.revisions import BookContext, Version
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


class Restore(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: Version
    version: Version


def guarded(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except (ToolError, StructureError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except BookNotFoundError as exc:
        raise HTTPException(404, "书籍或版本不存在") from exc
    except VersionConflictError as exc:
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


@router.get("")
def books(tenant: Tenant, space: Space, offset: int = 0):
    offset = max(0, offset)
    with space.repository._tenant_cursor(tenant) as cur:
        rows = cur.execute(
            """SELECT b.book_id,b.title,left(b.author,256) AS author,left(b.language,64) AS language,b.created_at,b.current_version,v.size_bytes,
            (SELECT max(r.created_at) FROM agent_runs r WHERE r.tenant_id=b.tenant_id AND b.book_id=ANY(r.book_ids)) AS last_used
            FROM books b JOIN book_versions v ON v.tenant_id=b.tenant_id AND v.book_id=b.book_id AND v.version=b.original_version
            WHERE b.tenant_id=%s ORDER BY b.created_at DESC,b.book_id OFFSET %s LIMIT 31""",
            (tenant, offset),
        ).fetchall()
    return dict(items=rows[:30], next_offset=offset + 30 if len(rows) > 30 else None)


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
    return guarded(inspect, loaded.snapshot, InspectArgs())


@router.post("/{book_id}/compare")
def compare(book_id: str, options: DiffArgs, tenant: Tenant, space: Space):
    return guarded(diff, BookContext(space, tenant, book_id), options)


@router.get("/{book_id}/versions")
def history(book_id: str, tenant: Tenant, space: Space):
    current = guarded(space.repository.get_book, tenant, book_id).current_version
    return [
        dict(
            current=v.version == current,
            version=v.version,
            parent_version=v.parent_version,
            kind=v.kind,
            size_bytes=v.size_bytes,
            size_kind="uncompressed" if v.object_key.startswith("cas:") else "archive",
        )
        for v in guarded(space.list_versions, tenant, book_id)
    ]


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
    data = guarded(space.download_bytes, tenant, target)
    if target.version == target.record.original_version:
        return Response(
            data,
            media_type="application/epub+zip",
            headers={
                "Content-Disposition": "attachment; filename=original.epub",
                "Cache-Control": "no-store",
                "X-Book-Version": target.version,
                "X-EPUB-SHA256": target.version,
            },
        )
    original = guarded(space.store.get, tenant, target.record.original_version)
    response = guarded(validated, original, working_copy=data)
    response.headers["X-Book-Version"] = target.version
    response.headers["X-EPUB-SHA256"] = sha256(data).hexdigest()
    return response
