"""Catalog discovery is distinct from user-authorized content access."""

from time import time
from uuid import uuid4

from langchain.tools import ToolRuntime, tool
from psycopg.types.json import Jsonb

from .inbox import locked, pending
from .task_tools import operation

REQUEST_LIFETIME = 1800


def select_books(cur, tenant, key, ids):
    rows = cur.execute(
        "SELECT book_id FROM books WHERE tenant_id=%s AND book_id=ANY(%s) ORDER BY book_id FOR KEY SHARE",
        (tenant, ids),
    ).fetchall()
    if len(rows) != len(ids):
        raise LookupError
    if not cur.execute(
        "UPDATE agent_sessions SET selected=%s WHERE tenant_id=%s AND id=%s",
        (ids, tenant, key),
    ).rowcount:
        raise LookupError


def catalog(store, query="", author="", language="", offset=0, limit=30):
    with store.cursor() as cur:
        rows = cur.execute(
            """SELECT book_id,title,left(author,256) AS author,left(language,64) AS language FROM books
        WHERE tenant_id=%s AND strpos(lower(title),lower(%s))>0
        AND strpos(lower(coalesce(author,'')),lower(%s))>0
        AND strpos(lower(coalesce(language,'')),lower(%s))>0
        ORDER BY title,book_id OFFSET %s LIMIT %s""",
            (store.tenant, query, author, language, max(0, offset), limit + 1),
        ).fetchall()
    return dict(
        ok=True,
        items=rows[:limit],
        next_offset=offset + limit if len(rows) > limit else None,
    )


def request_books(store, run, op, items):
    with store.cursor() as cur:
        row = store.inbox.owned(cur, run)
        if any(g["operation"] == op for g in row["grants"]):
            return {"ok": True, "processed": True}
        if row["access_request"]:
            return {"ok": False, "error": "request_pending"}
        candidates = [i for i in items if i["book_id"] not in row["book_ids"]]
        if not candidates:
            return {"ok": True, "items": items}
        request = dict(
            id=str(uuid4()),
            items=candidates,
            operation=op,
            expires=time() + REQUEST_LIFETIME,
        )
        cur.execute(
            "UPDATE agent_runs SET access_request=%s WHERE tenant_id=%s AND id=%s",
            (Jsonb(request), store.tenant, run.id),
        )
        cur.execute(
            "SELECT agent_emit(%s,%s,%s,'references',%s)",
            (store.tenant, run.session_id, run.id, Jsonb(request)),
        )
        return {"ok": True, "pending": True, "request_id": request["id"]}


def confirm(store, key, token, ids):
    with store.cursor() as cur:
        row = locked(cur, store.tenant, key)
        req = row["access_request"]
        if (
            not req
            or req["id"] != str(token)
            or row["status"] not in {"waiting", "paused", "running", "queued"}
        ):
            raise LookupError
        if ids and (
            time() > req["expires"]
            or not set(ids) <= {b["book_id"] for b in req["items"]}
        ):
            raise LookupError
        selected = cur.execute(
            "SELECT selected FROM agent_sessions WHERE tenant_id=%s AND id=%s FOR UPDATE",
            (store.tenant, row["session_id"]),
        ).fetchone()["selected"]
        select_books(
            cur, store.tenant, row["session_id"], list(dict.fromkeys(selected + ids))
        )
        allowed = list(dict.fromkeys(row["book_ids"] + ids))
        grants = row["grants"] + [
            dict(operation=req["operation"], id=req["id"], book_ids=ids)
        ]
        status = row["status"]
        if status == "waiting" and not pending(row["questions"]):
            status = "queued"
        cur.execute(
            """UPDATE agent_runs SET access_request=NULL,book_ids=%s,book_id=%s,grants=%s,status=%s WHERE tenant_id=%s AND id=%s""",
            (
                allowed,
                allowed[0] if allowed else None,
                Jsonb(grants),
                status,
                store.tenant,
                key,
            ),
        )
        cur.execute(
            "SELECT agent_emit(%s,%s,%s,'references',%s)",
            (store.tenant, row["session_id"], key, Jsonb({"book_ids": allowed})),
        )
        return allowed


def library_tool(store, run):
    @tool
    def search_library(
        runtime: ToolRuntime,
        query: str = "",
        author: str = "",
        language: str = "",
        offset: int = 0,
        request_access: bool = False,
    ):
        """按书名、作者或语言查书目。需新增正文访问时设 request_access=true，请用户选择本页候选。"""
        page = catalog(store, query, author, language, offset)
        if request_access:
            return request_books(store, run, operation(runtime), page["items"])
        return page

    return search_library
