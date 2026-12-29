"""Tenant-bound library actions. A selection is always checked as a unit."""

from io import BytesIO
from zipfile import ZIP_STORED, ZipFile

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

from .epub.container import MAX_XML_BYTES, open_snapshot, parse, resolve
from .library import Space, Tenant, download, guarded

router = APIRouter(prefix="/api/books")
MAX_COVER = 12 * 1024 * 1024
EXPORT_LIMIT = 256 * 1024 * 1024


class Selection(BaseModel):
    book_ids: list[str] = Field(min_length=1, max_length=500)


def cover_image(data):
    with open_snapshot(data) as archive:

        def xml(path):
            if archive.getinfo(path).file_size > MAX_XML_BYTES:
                raise ValueError
            return parse(archive.read(path))

        package = xml("META-INF/container.xml").find(".//{*}rootfile")
        if package is None:
            return
        opf = package.attrib["full-path"]
        root = xml(opf)
        legacy = root.find("./{*}metadata/{*}meta[@name='cover']")
        identifier = legacy.get("content") if legacy is not None else None
        for item in root.findall("./{*}manifest/{*}item"):
            if "cover-image" not in item.get("properties", "").split() and not (
                identifier and item.get("id") == identifier
            ):
                continue
            path = resolve(opf, item.attrib["href"])
            if archive.getinfo(path).file_size > MAX_COVER:
                return
            image = archive.read(path)
            for magic, media in [
                (b"\x89PNG\r\n\x1a\n", "image/png"),
                (b"\xff\xd8\xff", "image/jpeg"),
                (b"GIF8", "image/gif"),
            ]:
                if image.startswith(magic):
                    return Response(
                        image,
                        media_type=media,
                        headers={
                            "X-Content-Type-Options": "nosniff",
                            "Cache-Control": "private, no-cache",
                        },
                    )


@router.get("/{book_id}/cover")
def cover(book_id: str, space: Space, tenant: Tenant):
    book = guarded(space.load_book, tenant, book_id)
    try:
        result = guarded(cover_image, book.snapshot)
    except HTTPException as error:
        if error.status_code != 422:
            raise
        result = None
    return result or Response(status_code=204)


@router.post("/export")
def export(body: Selection, space: Space, tenant: Tenant):
    output = BytesIO()
    keys = list(dict.fromkeys(body.book_ids))
    targets = [guarded(space.repository.get_book, tenant, k) for k in keys]
    if len(keys) == 1:
        return download(keys[0], tenant, space, targets[0].current_version)
    with ZipFile(output, "w", ZIP_STORED) as archive:
        for index, target in enumerate(targets, 1):
            data = download(target.book_id, tenant, space, target.current_version).body
            if output.tell() + len(data) > EXPORT_LIMIT:
                raise HTTPException(413, "文件过大，请分批导出")
            archive.writestr(f"book-{index:03d}.epub", data)
    return Response(
        output.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": "attachment; filename=books.zip",
            "Cache-Control": "no-store",
        },
    )


@router.post("/delete")
def delete(body: Selection, space: Space, tenant: Tenant):
    ids = list(dict.fromkeys(body.book_ids))
    with space.repository._tenant_cursor(tenant) as cur:
        # Lock in the same order as submit. No active assignment may lose its book.
        cur.execute(
            "SELECT id FROM agent_sessions WHERE tenant_id=%s AND selected && %s ORDER BY id FOR UPDATE",
            (tenant, ids),
        )
        if cur.execute(
            "SELECT book_id FROM books WHERE tenant_id=%s AND book_id=ANY(%s) ORDER BY book_id FOR UPDATE",
            (tenant, ids),
        ).rowcount != len(ids):
            raise HTTPException(404, "部分书籍不存在，请刷新书库")
        if cur.execute(
            """SELECT 1 FROM agent_runs WHERE tenant_id=%s AND book_ids && %s
            AND status NOT IN ('completed','cancelled') LIMIT 1""",
            (tenant, ids),
        ).fetchone():
            raise HTTPException(409, "有未结束的任务正在引用书籍，请先完成或取消任务")
        cur.execute(
            """UPDATE agent_sessions SET selected=ARRAY(SELECT id FROM unnest(selected) AS x(id) WHERE NOT(id=ANY(%s)))
            WHERE tenant_id=%s AND selected && %s""",
            (ids, tenant, ids),
        )
        cur.execute(
            "UPDATE agent_runs SET book_id=NULL WHERE tenant_id=%s AND book_id=ANY(%s)",
            (tenant, ids),
        )
        cur.execute(
            "DELETE FROM books WHERE tenant_id=%s AND book_id=ANY(%s)", (tenant, ids)
        )
    return {"deleted": ids}
