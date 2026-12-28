"""Only the parent graph receives these capabilities."""

from typing import Annotated, Literal

from langchain.tools import ToolRuntime, tool
from pydantic import Field

from .ledger import failure
from .proposals import describe, expand_details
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
        """异步委派只读检查。传当前书籍 ID 列表、目标、范围与必要背景。子任务不继承对话。"""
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
        """追加子任务指令，空闲时带历史重新排队。"""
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

    @tool
    def read_proposal(
        proposal_id: str,
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        status: str | None = None,
        items: list[str] | None = None,
    ):
        """按状态分页查看提案，传 items 条目或组编号展开原文与改法。"""
        data = team.ledger.read()
        proposal = data.get("proposals", {}).get(proposal_id)
        if not proposal:
            return failure("unknown_proposal")
        record = next(
            r
            for r in data["tasks"][proposal["task_id"]]
            if r["run_id"] == proposal["run_id"]
        )
        page = describe(proposal, offset, limit, status, items)
        if items:
            expand_details(
                page,
                team.drafts[proposal.get("book_id", team.run.book_id)].frames[
                    proposal["frame"]
                ],
            )
        return dict(
            page,
            book_id=proposal.get("book_id", team.run.book_id),
            evidence=record["summary"],
            scope=record["scope"],
            instruction_seq=proposal["seen"],
        )

    @tool
    def review_proposal(
        proposal_id: str,
        runtime: ToolRuntime,
        accept: Literal["all"] | list[str] | None = None,
        reject: list[str] | None = None,
        defer: list[str] | None = None,
    ):
        """批量决策条目或组。accept=all 跨页接受全部待决项，扣除 reject 和 defer。接受项立即进入草稿，结束时复检保存。"""
        proposal = team.ledger.read().get("proposals", {}).get(proposal_id)
        if not proposal:
            return failure("unknown_proposal")
        draft = team.drafts.get(proposal.get("book_id", team.run.book_id))
        if not draft:
            return failure("stale_book")
        return draft.review(
            operation(runtime),
            proposal_id,
            state.context.seen,
            accept or [],
            reject or [],
            defer or [],
        )

    return [
        delegate_task,
        send_message,
        wait_agent,
        cancel_task,
        read_proposal,
        review_proposal,
    ]
