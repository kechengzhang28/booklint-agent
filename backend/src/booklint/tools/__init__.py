"""Book tool registry. Callers supply the book separately from model arguments."""

from time import perf_counter

from .catalog import ListArgs, list_entries
from .check import CheckArgs, check_epub
from .common import ToolError
from .comparison import DiffArgs, diff
from .inspect import InspectArgs, inspect
from .read import ReadArgs, read
from .revisions import Batch, BookContext, edit
from .search import SearchArgs, search

TOOLS = {
    "inspect": (InspectArgs, inspect),
    "list": (ListArgs, list_entries),
    "read": (ReadArgs, read),
    "search": (SearchArgs, search),
    "edit": (Batch, edit),
    "diff": (DiffArgs, diff),
    "check": (CheckArgs, check_epub),
}


def run_tool(data, name, args):
    _, fn = TOOLS[name]
    start = perf_counter()
    kwargs = {}
    if name in {"edit", "diff"}:
        if not isinstance(data, BookContext):
            raise ToolError("此操作需要已入库书籍的工作区上下文")
    elif isinstance(data, BookContext):
        current = data.load()
        # Diagnose the uploaded container itself, including its exact ZIP layout.
        if name == "check" and current.version == current.record.original_version:
            kwargs["original"] = data.space.download_bytes(data.tenant, current)
        data = current.snapshot
    result = fn(data, args, **kwargs)
    return {"result": result, "duration_ms": round((perf_counter() - start) * 1000, 2)}


__all__ = ["TOOLS", "ToolError", "run_tool"]
