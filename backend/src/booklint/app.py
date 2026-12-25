from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

app = FastAPI(title="BookLint Agent")
static = Path(__file__).with_name("static")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"service": "booklint-agent", "status": "ok"}


if static.is_dir():
    app.mount("/", StaticFiles(directory=static, html=True))


def main() -> None:
    uvicorn.run(app, host="127.0.0.1", port=8000)
