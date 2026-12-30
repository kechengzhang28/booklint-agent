"""HTTP adapter for durable single-book sessions."""

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from .agent.models import ConfigurationError, load_settings
from .library import Tenant, create_workspace, current_tenant
from .scheduler.inbox import PublishingError
from .scheduler.ledger import limit
from .scheduler.report import bundle, markdown
from .scheduler.runtime import Scheduler
from .scheduler.scope import catalog, confirm, select_books

router = APIRouter(prefix="/api/sessions")


@asynccontextmanager
async def lifespan(app):
    directory = Path(os.getenv("BOOKLINT_CONFIG_DIR", "config"))
    if not os.getenv("BOOKLINT_ROOT"):
        yield
        return
    space = await asyncio.to_thread(create_workspace)
    app.state.workspace = space
    try:
        if not (directory / "settings.toml").exists():
            yield
            return
        scheduler = Scheduler(space, current_tenant(), load_settings(directory))
        app.state.scheduler = scheduler
        service = asyncio.create_task(scheduler.serve())
        try:
            yield
        finally:
            scheduler.stopping = True
            scheduler.wake.set()
            await service
            del app.state.scheduler
    finally:
        del app.state.workspace
        await asyncio.to_thread(space.repository.close)


def get_scheduler(request: Request, tenant: Tenant):
    scheduler = getattr(request.app.state, "scheduler", None)
    if scheduler is None or scheduler.store.tenant != tenant:
        raise HTTPException(503, "未启用当前租户的 Agent 调度")
    return scheduler


Runtime = Annotated[Scheduler, Depends(get_scheduler)]


class NewSession(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=160)


class Submit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    book_id: str | None = Field(default=None, min_length=1, max_length=128)
    book_ids: list[str] | None = None
    prompt: str = Field(min_length=1, max_length=16000)
    mode: Literal["report", "repair"] = "report"
    autonomy: Literal["writing", "standard", "automatic"] = "standard"
    request_id: UUID | None = None
    model_id: str | None = None
    compression_model_id: str | None = None
    subagent_model_id: str | None = None
    preferences: str = Field(default="", max_length=4000)


@router.post("", status_code=201)
def create(body: NewSession, runtime: Runtime):
    return {"id": runtime.store.create(body.title)}


@router.get("")
def sessions(runtime: Runtime, query: str = ""):
    return runtime.store.sessions(query[:256])


class UpdateSession(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str | None = Field(None, min_length=1, max_length=160)
    pinned: bool | None = None


@router.patch("/{key}")
def update_session(key: UUID, body: UpdateSession, runtime: Runtime):
    with runtime.store.cursor() as cur:
        row = cur.execute(
            """UPDATE agent_sessions SET title=coalesce(%s,title),pinned=coalesce(%s,pinned)
            WHERE tenant_id=%s AND id=%s RETURNING id,title,pinned""",
            (body.title, body.pinned, runtime.store.tenant, key),
        ).fetchone()
        if not row:
            raise HTTPException(404, "对话不存在")
        return row


@router.get("/usage")
def usage(runtime: Runtime, session_id: UUID | None = None):
    from .scheduler.usage import aggregate, read_calls

    with runtime.store.cursor() as cur:
        rows = cur.execute(
            """SELECT r.id,r.status,r.created_at,r.session_id,s.title,r.model_id,
          r.result->'report'->'usage' AS usage,
          jsonb_array_length(coalesce(r.result->'events','[]'::jsonb)) AS tools,
          r.result->'report'->'elapsed_seconds' AS seconds
          FROM agent_runs r JOIN agent_sessions s ON r.tenant_id=s.tenant_id AND r.session_id=s.id
          WHERE r.tenant_id=%s AND ((%s::uuid IS NULL AND r.created_at>=now()-interval '32 days'
          AND r.status IN ('completed','cancelled','paused','running')) OR r.session_id=%s)
          ORDER BY r.created_at DESC""",
            (runtime.store.tenant, session_id, session_id),
        ).fetchall()
        # Published reports already contain the frozen summary.
        ids = [r["id"] for r in rows if session_id or not r["usage"]]
        groups = read_calls(cur, runtime.store.tenant, ids)
        for row in rows:
            calls = groups.get(row["id"])
            if calls:
                row["usage"] = aggregate(calls)
            if session_id:
                row["model_calls"] = calls or []
        return [r for r in rows if r["usage"] or session_id]


class Limits(BaseModel):
    max_children: int = Field(ge=0, le=8, strict=True)


@router.get("/settings/delegation")
def delegation(runtime: Runtime):
    return {
        "max_children": limit(runtime.store),
        "models": [item.id for item in runtime.settings.models],
    }


@router.put("/settings/delegation")
def set_delegation(body: Limits, runtime: Runtime):
    return {"max_children": limit(runtime.store, body.max_children)}


@router.get("/{key}")
def history(key: UUID, runtime: Runtime):
    try:
        return runtime.store.history(key)
    except LookupError as exc:
        raise HTTPException(404, "对话不存在") from exc


@router.delete("/{key}", status_code=204)
def delete(key: UUID, runtime: Runtime):
    try:
        runtime.store.delete(key)
    except LookupError as exc:
        raise HTTPException(404, "对话不存在") from exc
    return Response(status_code=204)


@router.post("/{key}/runs", status_code=202)
async def submit(key: UUID, body: Submit, runtime: Runtime):
    try:
        if body.book_ids is not None and body.book_id is not None:
            raise HTTPException(422, "请只使用 book_ids 或 book_id")
        selection = runtime.settings.resolve(
            main=body.model_id,
            compression=body.compression_model_id,
            subagent=body.subagent_model_id,
        )
        run = await asyncio.to_thread(
            runtime.store.submit,
            key,
            body.book_id,
            body.prompt,
            body.mode,
            selection.main.id,
            selection.compression.id,
            body.autonomy,
            body.request_id,
            selection.subagent.id,
            body.book_ids,
            body.preferences,
        )
    except ConfigurationError as exc:
        raise HTTPException(422, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, "对话或书籍不存在") from exc
    runtime.wake.set()
    return {"id": run}


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=16000)


class Instruction(Message):
    message_id: UUID
    question_id: UUID | None = None


@router.post("/runs/{key}/messages")
async def send(key: UUID, body: Instruction, runtime: Runtime):
    try:
        item = await asyncio.to_thread(
            runtime.store.inbox.send, key, body.message_id, body.text, body.question_id
        )
    except PublishingError as exc:
        raise HTTPException(409, "任务已进入最终发布，请选择完成后发送") from exc
    except LookupError as exc:
        raise HTTPException(409, "任务已结束、问题已回答或消息编号冲突") from exc
    runtime.wake.set()
    return item


@router.patch("/queue/{key}")
def edit_queue(key: UUID, body: Message, runtime: Runtime):
    try:
        runtime.store.inbox.queue(key, text=body.text)
    except LookupError as exc:
        raise HTTPException(409, "排队项不可编辑") from exc
    return {"id": key}


@router.post("/queue/{key}/steer/{target}")
def promote(key: UUID, target: UUID, runtime: Runtime):
    try:
        runtime.store.inbox.queue(key, target=target)
    except PublishingError as exc:
        raise HTTPException(409, "任务已进入最终发布，请选择完成后发送") from exc
    except LookupError as exc:
        raise HTTPException(
            409, "仅可向同会话、同书籍、相同授权的当前任务提前发送"
        ) from exc
    return {"id": key}


@router.get("/{key}/snapshot")
def snapshot(key: UUID, runtime: Runtime):
    try:
        return runtime.store.snapshot(key)
    except LookupError as exc:
        raise HTTPException(404, "对话不存在") from exc


async def event_stream(store, key, after, events):
    idle = 0
    while True:
        for row in events:
            after = row["seq"]
            data = json.dumps(
                {"session_id": str(key), **row}, ensure_ascii=False, default=str
            )
            yield f"id: {after}\nevent: {row['kind']}\ndata: {data}\n\n"
            if row["kind"] == "reset":
                return
        if not events:
            if idle % 30 == 0:
                yield ": heartbeat\n\n"
            idle += 1
            await asyncio.sleep(0.5)
        try:
            events = await asyncio.to_thread(store.inbox.replay, key, after)
        except LookupError:
            return


@router.get("/{key}/events")
async def events(
    key: UUID,
    runtime: Runtime,
    after: Annotated[int, Query(ge=0)] = 0,
    last_event_id: Annotated[int | None, Header(ge=0)] = None,
):
    cursor = after if last_event_id is None else last_event_id
    try:
        first = await asyncio.to_thread(runtime.store.inbox.replay, key, cursor)
    except LookupError as exc:
        raise HTTPException(404, "对话不存在") from exc
    return StreamingResponse(
        event_stream(runtime.store, key, cursor, first),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    book_ids: list[str]


@router.get("/library/search")
def search(
    runtime: Runtime,
    query: str = "",
    author: str = "",
    language: str = "",
    offset: int = 0,
):
    return catalog(runtime.store, query, author, language, offset)


@router.put("/{key}/references")
def references(key: UUID, body: Selection, runtime: Runtime):
    ids = list(dict.fromkeys(body.book_ids))
    try:
        with runtime.store.cursor() as cur:
            select_books(cur, runtime.store.tenant, key, ids)
            cur.execute(
                "SELECT agent_emit(%s,%s,%s,'references',%s)",
                (runtime.store.tenant, key, key, Jsonb(dict(selected=ids))),
            )
        return {"selected": ids}
    except LookupError as exc:
        raise HTTPException(404, "书籍或会话不可用") from exc


@router.post("/runs/{key}/references/{token}")
async def authorize(key: UUID, token: UUID, body: Selection, runtime: Runtime):
    try:
        ids = await asyncio.to_thread(confirm, runtime.store, key, token, body.book_ids)
    except LookupError as exc:
        raise HTTPException(409, "候选已失效或所选书籍不在候选范围内") from exc
    runtime.wake.set()
    return {"book_ids": ids}


def report_for(runtime, key):
    with runtime.store.cursor() as cur:
        row = cur.execute(
            """SELECT result->'report' AS report FROM agent_runs
            WHERE tenant_id=%s AND id=%s AND status='completed'""",
            (runtime.store.tenant, key),
        ).fetchone()
    if not row or not row["report"]:
        raise HTTPException(404, "报告不可用")
    return row["report"]


@router.get("/runs/{key}/report.md")
def report_download(key: UUID, runtime: Runtime):
    return Response(
        markdown(report_for(runtime, key)),
        media_type="text/markdown",
        headers={
            "Content-Disposition": "attachment; filename=report.md",
            "Cache-Control": "no-store",
        },
    )


@router.post("/runs/{key}/bundle")
def deliver(key: UUID, body: Selection, runtime: Runtime):
    try:
        output = bundle(runtime, report_for(runtime, key), body.book_ids)
    except LookupError as exc:
        raise HTTPException(409, "请选择报告内的书籍") from exc
    return Response(
        output,
        media_type="application/zip",
        headers={
            "Content-Disposition": "attachment; filename=delivery.zip",
            "Cache-Control": "no-store",
        },
    )


@router.post("/runs/{key}/{action}")
async def control(
    key: UUID, action: Literal["pause", "resume", "cancel"], runtime: Runtime
):
    try:
        return {"status": await runtime.control(key, action)}
    except LookupError as exc:
        raise HTTPException(409, "任务不存在或状态不允许该操作") from exc
