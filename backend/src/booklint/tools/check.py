"""Read-only check tool: adapt EPUBCheck diagnostics with filtering and pagination."""

from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .. import validation
from ..epub import inspect_book
from ..epub.snapshot import Snapshot

SEVERITY_ORDER = {"FATAL": 0, "ERROR": 1, "WARNING": 2}


class CheckArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    severity: Literal["all", "fatal", "error", "warning"] = Field(
        default="all", description="按严重性筛选问题：all、fatal、error 或 warning"
    )
    path: str | None = Field(
        default=None,
        min_length=1,
        max_length=512,
        description="按位置路径精确筛选（如 O/a.xhtml）",
    )
    offset: int = Field(default=0, ge=0, description="跳过的条目数，从 0 开始")
    limit: int = Field(default=20, ge=1, le=50, description="单页问题上限")


def _sort_key(issue: dict) -> tuple[int, str, int, int, str]:
    locations = issue.get("locations") or []
    first = locations[0] if locations else {}
    return (
        SEVERITY_ORDER.get(issue["level"], 9),
        first.get("path") or "",
        first.get("line") or 0,
        first.get("column") or 0,
        issue.get("code") or "",
    )


def _matches_filter(issue: dict, args: CheckArgs) -> bool:
    if args.severity != "all" and issue["level"] != args.severity.upper():
        return False
    if args.path is not None:
        locations = issue.get("locations") or []
        return any(loc.get("path") == args.path for loc in locations)
    return True


def check_epub(data: Snapshot, args: CheckArgs, *, original: bytes | None = None):
    """用 EPUBCheck 诊断格式，不自动修复。按报告位置 read，排版效果另行核对。"""
    if not validation.slots.acquire(blocking=False):
        raise HTTPException(429, "已有校验任务，请稍后重试")
    try:
        inspect_book(data, tolerant=True)
        issues = validation.check(original if original is not None else data.pack())
    finally:
        validation.slots.release()

    summary = {
        "total": len(issues),
        "fatal": sum(i["level"] == "FATAL" for i in issues),
        "error": sum(i["level"] == "ERROR" for i in issues),
        "warning": sum(i["level"] == "WARNING" for i in issues),
    }
    filtered = sorted(
        (i for i in issues if _matches_filter(i, args)),
        key=_sort_key,
    )
    end = args.offset + args.limit
    return {
        "version": data.version,
        "status": "issues_found" if issues else "ok",
        "summary": summary,
        "severity": args.severity,
        "path": args.path,
        "offset": args.offset,
        "filtered_total": len(filtered),
        "items": filtered[args.offset : end],
        "next_offset": end if end < len(filtered) else None,
    }
