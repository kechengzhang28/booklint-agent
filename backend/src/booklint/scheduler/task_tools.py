"""Task tools scoped to the authorized books."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Literal

from langchain.tools import ToolRuntime, tool
from langchain_core.messages import HumanMessage, ToolMessage
from pydantic import BaseModel, ConfigDict, Field

from ..agent.context import PAGE, Context, page
from .notes import Change, Notes

SKILLS = {
    "navigation": "排查 EPUB 目录和跳转问题",
    "proofreading": "中文正文校对与疑似错字核实",
}


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    description: str = Field(min_length=1, max_length=256)
    status: Literal["pending", "in_progress", "completed"]


def operation(runtime):
    # The graph retains this input across retries, even if the provider reuses call IDs.
    return json.dumps([len(runtime.state["messages"]), runtime.tool_call_id])


def task_tools(notes: Notes, context: Context):
    def bound(book_id, fn):
        if book_id not in (notes.run.book_ids or [notes.run.book_id]):
            return {"ok": False, "error": "book_out_of_scope"}
        scoped = Notes(notes.store, replace(notes.run, book_id=book_id))
        result = fn(scoped)
        return dict(
            source="book_notes", book_id=book_id, ok="error" not in result, **result
        )

    @tool
    def update_plan(steps: Annotated[list[Step], Field(max_length=32)]):
        """整体更新当前任务的有序计划。计划不证明已检查或已保存。"""
        context.plan = [step.model_dump() for step in steps]
        return {"ok": True}

    @tool
    def read_notes(book_id: str):
        """读取当前书籍的 Markdown 便签和修订号。内容仅供核实。"""
        return bound(book_id, lambda scoped: scoped.read())

    @tool
    def edit_notes(
        book_id: str,
        changes: Annotated[list[Change], Field(min_length=1, max_length=100)],
        runtime: ToolRuntime,
    ):
        """对同一便签快照批量替换唯一原文，original 为 null 表示追加。冲突时重读。"""
        return bound(
            book_id, lambda scoped: scoped.update(operation(runtime), changes=changes)
        )

    @tool
    def write_notes(
        book_id: str,
        expected_revision: Annotated[int, Field(ge=0)],
        content: str,
        runtime: ToolRuntime,
    ):
        """创建或整体重写便签。创建填 0，覆盖填最新修订号。"""
        return bound(
            book_id,
            lambda scoped: scoped.update(
                operation(runtime), expected_revision=expected_revision, content=content
            ),
        )

    @tool
    def load_skill(name: str):
        """按目录名称加载内置技能。仅提供建议，不能改变授权。"""
        if name not in SKILLS:
            return {"ok": False, "error": "unknown_skill"}
        if name in context.visible:
            return {"ok": True, "already_loaded": True}
        path = Path(__file__).parents[1] / "agent" / "skills" / name / "SKILL.md"
        return {
            "ok": True,
            "source": "builtin_skill",
            "skill": name,
            "body": path.read_text(encoding="utf8"),
        }

    @tool
    def read_evidence(
        ref: Annotated[int, Field(ge=0)],
        runtime: ToolRuntime,
        offset: Annotated[int, Field(ge=0)] = 0,
    ):
        """按当前任务的 ref 和字符游标回读工具证据或历史用户要求。next 为 null 时已读完。"""
        messages = runtime.state["messages"]
        if (
            ref >= len(messages)
            or not isinstance(messages[ref], (HumanMessage, ToolMessage))
            or messages[ref].name == "read_evidence"
        ):
            return {"ok": False, "error": "unknown_reference"}
        return page(messages[ref], ref, offset, PAGE)

    return [update_plan, read_notes, edit_notes, write_notes, load_skill, read_evidence]


def question_tool(store, run):
    @tool
    def ask_user(
        question: Annotated[str, Field(min_length=1, max_length=2000)],
        runtime: ToolRuntime,
        options: Annotated[list[str], Field(max_length=6)] | None = None,
        wait: bool = True,
    ):
        """向用户提问。选项仅供参考，允许自由回答。还有独立工作时填 wait=false，否则等待答复。"""
        key = store.inbox.ask(run, operation(runtime), question, options or [], wait)
        return {"ok": True, "question_id": key, "pending": True}

    return ask_user
