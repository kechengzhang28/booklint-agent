import zlib
from pathlib import Path
from zipfile import BadZipFile

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from lxml.etree import XMLSyntaxError
from starlette.concurrency import run_in_threadpool

from .epub.inspector import StructureError
from .library import router, upload
from .sessions import lifespan
from .sessions import router as sessions_router
from .shelf import router as shelf_router
from .validation import CheckUnavailableError, validate_archive

app = FastAPI(title="BookLint Agent", lifespan=lifespan)
app.include_router(sessions_router)
app.include_router(router)
app.include_router(shelf_router)
static = Path(__file__).with_name("static")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"service": "booklint-agent", "status": "ok"}


@app.post("/api/epub/validate")
async def validate(request: Request):
    data = await upload(request)
    try:
        return await run_in_threadpool(validate_archive, data)
    except CheckUnavailableError as exc:
        raise HTTPException(503, str(exc)) from exc
    except StructureError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ValueError:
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


if static.is_dir():
    app.mount("/", StaticFiles(directory=static, html=True))


def main() -> None:
    uvicorn.run(app, host="127.0.0.1", port=8000)
