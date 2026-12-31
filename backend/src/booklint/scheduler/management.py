"""Only the parent graph receives these capabilities."""

from typing import Annotated

from langchain.tools import ToolRuntime, tool
from pydantic import Field

from .findings import findings_tool
from .task_tools import operation

Text = Annotated[str, Field(min_length=1, max_length=6000)]


def management(team, state):
    @tool
    async def delegate_task(
        book_ids: list[str],
        goal: Text,
        scope: Text,
        runtime: ToolRuntime,
        context: str = "",
    ):
        """独立检查可并行委派。传书籍 ID 列表、目标、范围、必要背景和预期结果。子任务不继承对话，只读调查并报告证据位置与疑点。满额直接拒绝。"""
        return await team.command(
            operation(runtime),
            "delegate",
            state.context.seen,
            book_ids=book_ids,
            goal=goal,
            scope=scope,
            context=context,
        )

    @tool
    async def send_message(task_id: str, message: Text, runtime: ToolRuntime):
        """向运行中的子任务补充指令，空闲时带历史重新申请名额。"""
        return await team.command(
            operation(runtime),
            "message",
            state.context.seen,
            task_id=task_id,
            goal=message,
        )

    @tool
    async def cancel_task(task_id: str, runtime: ToolRuntime):
        """取消指定子任务，已取消的会话不能重启。"""
        return await team.command(
            operation(runtime), "cancel", state.context.seen, task_id=task_id
        )

    @tool
    async def wait_agent(task_ids: list[str], runtime: ToolRuntime):
        """没有独立工作时等待任一指定子任务本轮结束，用户引导可提前唤醒。"""
        return await team.wait(operation(runtime), task_ids, state.context.seen)

    return [
        delegate_task,
        send_message,
        wait_agent,
        cancel_task,
        findings_tool(team, state),
    ]
