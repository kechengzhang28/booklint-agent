import json
import os
import subprocess
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore

from fastapi import HTTPException, Response

from .epub import inspect_book
from .patch import apply_patch

slots = BoundedSemaphore(1)


def check(data):
    jar = os.getenv("EPUBCHECK_JAR")
    if not jar:
        raise HTTPException(503, "未配置 EPUBCheck")
    with TemporaryDirectory() as folder:
        book = Path(folder) / "book.epub"
        report = Path(folder) / "report.json"
        book.write_bytes(data)
        try:
            process = subprocess.run(
                ["java", "-Xmx384m", "-jar", jar, str(book), "--json", str(report)],
                timeout=60,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            messages = json.loads(report.read_text("utf8"))["messages"]

            def clean(value):
                return (
                    value.replace(book.as_uri(), "book.epub")
                    .replace(str(book), "book.epub")
                    .replace(book.as_posix(), "book.epub")
                )

            issues = [
                {
                    "code": m["ID"],
                    "level": m["severity"],
                    "message": clean(m["message"]),
                    "locations": [
                        {
                            "path": clean(loc.get("path") or ""),
                            "line": loc.get("line"),
                            "column": loc.get("column"),
                        }
                        for loc in m.get("locations", [])
                    ],
                }
                for m in messages
                if m["severity"] in {"FATAL", "ERROR", "WARNING"}
            ]
            if process.returncode not in (0, 1) or (process.returncode and not issues):
                raise ValueError()
            return issues
        except (OSError, subprocess.TimeoutExpired, KeyError, ValueError, TypeError):
            raise HTTPException(
                503, "EPUBCheck 未完成，请检查运行环境或稍后重试"
            ) from None


def summarize(issues):
    return {"issues": issues[:50], "total": len(issues)}


def warnings(issues):
    return Counter(
        (i["code"], i["message"], tuple(loc.get("path") for loc in i["locations"]))
        for i in issues
        if i["level"] == "WARNING"
    )


def validated(data, patch=None, *, working_copy: bytes | None = None):
    if not slots.acquire(blocking=False):
        raise HTTPException(429, "已有校验任务，请稍后重试")
    try:
        if patch is None and working_copy is None:
            inspect_book(data)
            return summarize(check(data))
        revised = working_copy if working_copy is not None else apply_patch(data, patch)
        before = check(data)
        after = check(revised)
        if any(i["level"] != "WARNING" for i in after) or warnings(after) - warnings(
            before
        ):
            raise HTTPException(
                422, "修订版仍有错误或新增警告，已停止导出。请先查看原书校验结果。"
            )
        return Response(
            revised,
            media_type="application/epub+zip",
            headers={
                "Content-Disposition": "attachment; filename=revised.epub",
                "X-Issues-Before": str(len(before)),
                "X-Issues-After": str(len(after)),
                "Cache-Control": "no-store",
            },
        )
    finally:
        slots.release()
