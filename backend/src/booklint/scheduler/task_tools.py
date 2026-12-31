"""Task tools scoped to the authorized books."""

import json
from typing import Annotated, Literal

from langchain.tools import ToolRuntime, tool
from pydantic import BaseModel, ConfigDict, Field

from ..agent.context import Context


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    description: str = Field(min_length=1, max_length=256)
    status: Literal["pending", "in_progress", "completed"]


def operation(runtime):
    # The graph retains this input across retries, even if the provider reuses call IDs.
    return json.dumps([runtime.state["messages"][-1].id, runtime.tool_call_id])


def task_tools(context: Context):
    @tool
    def update_plan(steps: Annotated[list[Step], Field(max_length=32)]):
        """整体更新当前任务的有序计划。计划不证明已检查或已保存。"""
        context.plan = [step.model_dump() for step in steps]
        return {"ok": True}

    return [update_plan]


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
