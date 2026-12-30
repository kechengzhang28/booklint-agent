"""Model-facing allowlist. The caller binds BookContext outside the model schema."""

from dataclasses import dataclass
from types import MappingProxyType
from zipfile import BadZipFile

import psycopg
from lxml.etree import XMLSyntaxError
from pydantic import BaseModel, ValidationError

from ..epub.deletion import DeleteConflictError
from ..epub.inspector import StructureError
from ..patch import PatchConflictError
from ..storage import BookNotFoundError, StorageError, VersionConflictError
from ..validation import CheckUnavailableError
from . import TOOLS, run_tool
from .anchors import (
    AgentInputError,
    Create,
    Delete,
    Move,
    Preview,
    SourceQuote,
    TextQuote,
    resolve_batch,
)
from .common import ToolError
from .revisions import BookContext, ResolvedPreview, preview_batch


@dataclass(frozen=True)
class Definition:
    model: type[BaseModel]
    description: str


READ_NAMES = ("inspect", "list", "read", "search", "check", "diff")
AGENT_TOOLS = MappingProxyType(
    {
        **{
            name: Definition(TOOLS[name][0], TOOLS[name][1].__doc__ or "")
            for name in READ_NAMES
        },
        "preview_text": Definition(
            Preview[TextQuote],
            "预览正文替换。先用 read 核对段落。修改标签请用 preview_source。不会写入。",
        ),
        "preview_source": Definition(
            Preview[SourceQuote],
            "预览 UTF-8 文件的单行源码替换。先用 search 定位。普通校对用 preview_text。",
        ),
        "preview_create": Definition(
            Preview[Create],
            "预览新增文本文件。先用 list 核对路径。已有文件用 preview_source。",
        ),
        "preview_move": Definition(
            Preview[Move],
            "预览移动或重命名及引用更新。核对 references，不覆盖已有文件。",
        ),
        "preview_delete": Definition(
            Preview[Delete], "预览删除无引用文件。不级联删除。冲突时先检查引用来源。"
        ),
    }
)


def agent_catalog():
    return [
        dict(
            name=name,
            description=spec.description,
            parameters=spec.model.model_json_schema(),
        )
        for name, spec in AGENT_TOOLS.items()
    ]


def failure(code, message, next_step, index=None, **details):
    return {
        "ok": False,
        "error": dict(
            code=code,
            message=message,
            next_step=next_step,
            change_index=index,
            **details,
        ),
    }


def _invalid(exc):
    issue = exc.errors(include_input=False, include_context=False, include_url=False)[0]
    loc = issue["loc"]
    index = (
        loc[1]
        if len(loc) > 1 and loc[0] == "changes" and isinstance(loc[1], int)
        else None
    )
    return failure(
        "invalid_arguments",
        "参数不符合工具定义",
        "根据字段路径和工具参数定义修正输入。",
        index,
        field=list(loc),
        reason=issue["type"],
    )


def _run_preview(current, args):
    if current.version != args.expected_version:
        raise VersionConflictError("版本已变化")
    batch = resolve_batch(current, args)
    return preview_batch(current, batch)


def run_agent_tool(book: BookContext, name: str, params: dict):
    """Validate model input before reading the caller-bound workspace."""
    result = execute_tool(book, name, params)
    return (
        {"ok": True, "result": result.result}
        if isinstance(result, ResolvedPreview)
        else result
    )


def execute_tool(
    book: BookContext, name: str, params: dict, *, current=None
) -> dict | ResolvedPreview:
    spec = AGENT_TOOLS.get(name)
    if spec is None:
        return failure("unknown_tool", "工具不可用", "仅使用工具清单中的名称。")
    index = None
    try:
        args = spec.model.model_validate(params)
        if name in READ_NAMES:
            return {"ok": True, "result": run_tool(book, name, args)["result"]}
        index = 0 if len(args.changes) == 1 else None
        return _run_preview(current if current is not None else book.load(), args)
    except AgentInputError as exc:
        return failure(exc.code, exc.message, exc.next_step, exc.index, **exc.details)
    except ValidationError as exc:
        return _invalid(exc)
    except VersionConflictError:
        return failure(
            "stale_version",
            "书籍版本已变化",
            "用 inspect 获取当前版本，重新搜索后再预览。",
        )
    except BookNotFoundError:
        return failure("not_found", "书籍或版本不可用", "请调用方核对书籍和版本。")
    except (StorageError, psycopg.Error, OSError):
        return failure("storage_unavailable", "书库暂不可用", "停止重试并通知调用方。")
    except (DeleteConflictError, PatchConflictError) as exc:
        return failure(
            "change_conflict", str(exc), "核对引用、目标路径和重复修改。", index
        )
    except (ToolError, StructureError) as exc:
        return failure(
            "unavailable_target",
            str(exc),
            "用 inspect 和 list 核对结构与可用资源。",
            index,
        )
    except CheckUnavailableError:
        return failure(
            "check_unavailable",
            "EPUBCheck 未完成",
            "稍后重试或检查校验服务。",
            status=503,
        )
    except (ValueError, OverflowError, KeyError, XMLSyntaxError, BadZipFile):
        return failure(
            "unsafe_operation",
            "无法安全执行整批操作",
            "核对原文、文件类型和包结构，必要时拆分预览。",
            index,
        )
