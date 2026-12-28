import zlib
from pathlib import Path
from zipfile import BadZipFile

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from lxml.etree import XMLSyntaxError
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from booklint.epub import inspect_book

from .epub.inspector import StructureError
from .library import router, upload
from .patch import Patch
from .sessions import lifespan
from .sessions import router as sessions_router
from .shelf import router as shelf_router
from .tools import TOOLS, ToolError, run_tool
from .validation import validated

app = FastAPI(title="BookLint Agent", lifespan=lifespan)
app.include_router(sessions_router)
app.include_router(router)
app.include_router(shelf_router)
static = Path(__file__).with_name("static")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"service": "booklint-agent", "status": "ok"}


@app.post("/api/epub/inspect")
async def inspect(request: Request):
    return await process(request, inspect_book)


@app.post("/api/epub/validate")
async def validate(request: Request):
    return await process(request, validated)


@app.post("/api/epub/revise")
async def revise(
    request: Request, version: str, chapter: int, paragraph: int, start: int, mark: str
):
    if mark not in {"，", "。"}:
        raise HTTPException(422, "仅支持复核重复中文逗号或句号")
    return await process(
        request, validated, Patch(version, chapter, paragraph, start, mark * 2, mark)
    )


async def process(request, operation, *args):
    data = await upload(request)
    try:
        return await run_in_threadpool(operation, data, *args)
    except (ToolError, StructureError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except ValueError as exc:
        if (
            operation is validated
            and args
            and str(exc)
            in {
                "版本或章节不匹配",
                "原文不匹配",
                "不修改签名或加密书籍",
                "章节缺失、重复引用或未完整解析",
                "只支持 UTF-8 章节",
            }
        ):
            raise HTTPException(422, str(exc)) from None
        raise HTTPException(422, "无法解析或安全修改 EPUB") from None
    except (
        BadZipFile,
        KeyError,
        XMLSyntaxError,
        OverflowError,
        AttributeError,
        RuntimeError,
        EOFError,
        zlib.error,
    ):
        raise HTTPException(
            422, "无法解析 EPUB，请检查文件结构、加密状态和大小限制。"
        ) from None


@app.get("/api/dev/tools")
def catalog():
    return [
        {"name": name, "description": fn.__doc__, "schema": model.model_json_schema()}
        for name, (model, fn) in TOOLS.items()
    ]


@app.post("/api/dev/tools/{name}")
async def execute(name: str, request: Request):
    if name not in TOOLS:
        raise HTTPException(404, "未注册的工具")
    model, _ = TOOLS[name]
    try:
        args = model.model_validate_json(request.headers.get("x-tool-args", "{}"))
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        key = ".".join(map(str, error["loc"]))[:64]
        raise HTTPException(422, f"参数不符合工具定义 {key} {error['msg']}") from exc
    return await process(request, run_tool, name, args)


if static.is_dir():

    @app.get("/dev", include_in_schema=False)
    def playground():
        return FileResponse(static / "index.html")

    app.mount("/", StaticFiles(directory=static, html=True))


def main() -> None:
    uvicorn.run(app, host="127.0.0.1", port=8000)
