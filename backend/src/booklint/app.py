from pathlib import Path
from zipfile import BadZipFile
from zlib import error as ZlibError

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from lxml.etree import XMLSyntaxError
from starlette.concurrency import run_in_threadpool

from booklint.epub import LIMIT, inspect_book

app = FastAPI(title="BookLint Agent")
static = Path(__file__).with_name("static")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"service": "booklint-agent", "status": "ok"}


@app.post("/api/epub/inspect")
async def inspect(request: Request):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > LIMIT:
            raise HTTPException(413, "文件超过 64 MiB")
        data.extend(chunk)
    try:
        return await run_in_threadpool(inspect_book, data)
    except (
        BadZipFile,
        KeyError,
        ValueError,
        XMLSyntaxError,
        OverflowError,
        AttributeError,
        RuntimeError,
        EOFError,
        ZlibError,
    ):
        raise HTTPException(
            422, "无法解析 EPUB，请检查文件结构、加密状态和大小限制。"
        ) from None


if static.is_dir():
    app.mount("/", StaticFiles(directory=static, html=True))


def main() -> None:
    uvicorn.run(app, host="127.0.0.1", port=8000)
