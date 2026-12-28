"""HTTP adapter for durable single-book sessions."""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from .agent.models import ConfigurationError, load_settings
from .library import Tenant, current_tenant, workspace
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
    model_id: str | None = None
    compression_model_id: str | None = None


@router.post("", status_code=201)
def create(body: NewSession, runtime: Runtime):
    return {"id": runtime.store.create(body.title)}


@router.get("")
def sessions(runtime: Runtime):
    return runtime.store.sessions()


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
            main=body.model_id, compression=body.compression_model_id
        )
        run = await asyncio.to_thread(
            runtime.store.submit,
            key,
            body.book_id,
            body.prompt,
            body.mode,
            selection.main.id,
            selection.compression.id,
        )
    except ConfigurationError as exc:
        raise HTTPException(422, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, "对话或书籍不存在") from exc
    runtime.wake.set()
    return {"id": run}


@router.post("/runs/{key}/{action}")
async def control(
    key: UUID, action: Literal["pause", "resume", "cancel"], runtime: Runtime
):
    try:
        return {"status": await runtime.control(key, action)}
    except LookupError as exc:
        raise HTTPException(409, "任务不存在或状态不允许该操作") from exc
