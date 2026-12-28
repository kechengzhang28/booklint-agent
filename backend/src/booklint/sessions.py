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
from pydantic import BaseModel, ConfigDict, Field

from .agent.models import ConfigurationError, load_settings
from .library import Tenant, current_tenant, workspace
from .scheduler.ledger import limit
from .scheduler.runtime import Scheduler

router = APIRouter(prefix="/api/sessions")


@asynccontextmanager
async def lifespan(app):
    directory = Path(os.getenv("BOOKLINT_CONFIG_DIR", "config"))
    if not os.getenv("BOOKLINT_ROOT") or not (directory / "settings.toml").exists():
        yield
        return
    scheduler = Scheduler(workspace(), current_tenant(), load_settings(directory))
    app.state.scheduler = scheduler
    service = asyncio.create_task(scheduler.serve())
    try:
        yield
    finally:
        scheduler.stopping = True
        scheduler.wake.set()
        await service
        del app.state.scheduler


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
    book_id: str = Field(min_length=1, max_length=128)
    prompt: str = Field(min_length=1, max_length=16000)
    mode: Literal["report", "repair"] = "report"
    autonomy: Literal["writing", "standard", "automatic"] = "standard"
    request_id: UUID | None = None
    model_id: str | None = None
    compression_model_id: str | None = None
    subagent_model_id: str | None = None


@router.post("", status_code=201)
def create(body: NewSession, runtime: Runtime):
    return {"id": runtime.store.create(body.title)}


@router.get("")
def sessions(runtime: Runtime):
    return runtime.store.sessions()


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


@router.post("/runs/{key}/{action}")
async def control(
    key: UUID, action: Literal["pause", "resume", "cancel"], runtime: Runtime
):
    try:
        return {"status": await runtime.control(key, action)}
    except LookupError as exc:
        raise HTTPException(409, "任务不存在或状态不允许该操作") from exc
