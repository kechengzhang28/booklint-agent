"""Task-local judgments, independent of EPUB write permission and model history."""

from typing import Annotated, Literal

from langchain.tools import ToolRuntime, tool
from pydantic import BaseModel, ConfigDict, Field

from .ledger import failure
from .task_tools import operation


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str | None = Field(
        None, min_length=1, description="新增时省略，更新时填已返回的编号"
    )
    type: Literal["doubt", "incomplete"] | None = None
    location: str | None = Field(None, min_length=1, max_length=512)
    reason: str | None = Field(None, min_length=1, max_length=1200)
    status: Literal["open", "resolved"] | None = None


def update(ledger, op, seen, book_id, changes):
    with ledger.change() as (data, parent):
        if op in data["ops"]:
            return data["ops"][op]
        if book_id not in parent["book_ids"]:
            return failure("book_out_of_scope")
        if parent["publishing"] or len(parent["instructions"]) != seen:
            return failure("stale_decision")
        existing = data.get("findings", {})
        updates = {}
        next_id = len(existing) + 1
        for index, change in enumerate(changes):
            fields = change.model_dump(exclude_none=True, exclude={"id"})
            if not change.id:
                if (
                    not change.type
                    or not change.location
                    or not change.reason
                    or change.status == "resolved"
                ):
                    return failure("invalid_finding", index=index)
                key = f"f{next_id}"
                next_id += 1
                updates[key] = dict(book_id=book_id, status="open") | fields
            else:
                key = change.id
                if (
                    key in updates
                    or not fields
                    or existing.get(key, {}).get("book_id") != book_id
                ):
                    return failure("invalid_finding", index=index)
                updates[key] = existing[key] | fields
        data["findings"] = existing | updates
        result = dict(ok=True, book_id=book_id, ids=list(updates))
        data["ops"][op] = result
        return result


def findings_tool(team, state):
    @tool
    def update_findings(
        book_id: str,
        findings: Annotated[list[Finding], Field(min_length=1)],
        runtime: ToolRuntime,
    ):
        """批量记录需要复核的 doubt 或未完成的 incomplete，新增提供 type、location、reason。更新传 id 和变化字段，解决时传 status=resolved。无需记录普通工具结果。"""
        return update(
            team.ledger, operation(runtime), state.context.seen, book_id, findings
        )

    return update_findings
