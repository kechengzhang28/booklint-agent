"""Read-only tool registry. Callers supply the book separately from model arguments."""

from time import perf_counter

from .catalog import ListArgs, list_entries
from .check import CheckArgs, check_epub
from .common import ToolError
from .inspect import InspectArgs, inspect
from .read import ReadArgs, read
from .search import SearchArgs, search

TOOLS = {
    "inspect": (InspectArgs, inspect),
    "list": (ListArgs, list_entries),
    "read": (ReadArgs, read),
    "search": (SearchArgs, search),
    "check": (CheckArgs, check_epub),
}


def run_tool(data, name, args):
    _, fn = TOOLS[name]
    start = perf_counter()
    result = fn(data, args)
    return {"result": result, "duration_ms": round((perf_counter() - start) * 1000, 2)}


__all__ = ["TOOLS", "ToolError", "run_tool"]
