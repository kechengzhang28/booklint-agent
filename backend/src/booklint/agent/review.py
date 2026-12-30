"""Scheduled review graph. Only the host can publish the working snapshot."""

import secrets
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from ..storage import StorageError, VersionConflictError
from ..tools.agent import AGENT_TOOLS, execute_tool
from ..tools.revisions import Batch, BookContext, ResolvedPreview
from .context import Context
from .models import ModelSpec, model_timeout
from .prompts import SYSTEM

if TYPE_CHECKING:
    from ..scheduler.team import Team

active_operation: ContextVar[str] = ContextVar("active_operation")
MAX_GRAPH_STEPS = 512


class Declaration(BaseModel):
    book_id: str
    goal: str = Field(min_length=1)
    chapters: list[int] = Field(default_factory=list)
    incomplete: str | None = None
    child_runs: list[str] = Field(default_factory=list)


class Doubt(BaseModel):
    book_id: str
    location: str = Field(min_length=1, max_length=512)
    reason: str = Field(min_length=1, max_length=1200)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(min_length=1)
    coverage: list[Declaration] = Field(default_factory=list)
    doubts: list[Doubt] = Field(default_factory=list)


class Event(BaseModel):
    name: str
    ok: bool
    error: str | None = None
    book_id: str | None = None
    version: str | None = None
    evidence: dict = Field(default_factory=dict)


def checked(events, book_id, versions):
    return any(
        e.ok and e.name == "check" and e.book_id == book_id and e.version in versions
        for e in events
    )


class Outcome(BaseModel):
    model_id: str
    base: str
    decision: Decision
    events: list[Event]
    plan: list[dict] = Field(default_factory=list)
    version: str | None = None
    report: dict = Field(default_factory=dict)
    paths: list[str] = Field(default_factory=list)


def evidence(name, args, result):
    data = {
        k: result[k]
        for k in (
            "path",
            "unit",
            "next",
            "total",
            "next_offset",
            "skipped",
            "truncated",
            "summary",
            "scope",
            "query",
            "offset",
        )
        if k in result
    }
    if name == "read":
        data.update(
            chapter=args.get("spine_index"),
            start=args.get("start", 1),
            column=args.get("column", 0),
            count=len(result.get("items", [])),
        )
    if name == "search":
        data.update(
            path=args.get("path"),
            chapter=args.get("spine_index"),
            hits=len(result.get("items", [])),
        )
    return data


class ReviewError(ValueError):
    pass


@dataclass
class Review:
    book: BookContext
    base: str
    mode: Literal["report", "repair"] = "report"
    events: list[Event] = field(default_factory=list)
    proposals: dict[str, Batch] = field(default_factory=dict)
    team: "Team | None" = None
    context: Context = field(default_factory=Context)
    books: dict[str, BookContext] | None = None
    owners: dict[str, str] = field(default_factory=dict)

    def current(self):
        current = self.book.load()
        if self.team is None and current.version != self.base:
            raise VersionConflictError("任务基准已变化，请重新检查")
        return current

    def resolve(self, key, preview, op):
        if self.team:
            response = self.team.drafts[key].write(op, self.context.seen, preview)
            if not response["ok"]:
                return {"ok": False, "error": {"code": response["error"]}}
            return {**response, "result": preview.result}
        ticket = secrets.token_hex(6)
        self.proposals[ticket] = preview.batch
        self.owners[ticket] = key
        return {"ok": True, "result": preview.result, "proposal_id": ticket}

    def invoke(self, name, public, direct, params):
        books = self.books if self.books is not None else {self.book.book_id: self.book}
        key = params.pop("book_id", None)
        if key is None and len(books) == 1:
            key = next(iter(books))
        if not isinstance(key, str) or key not in books:
            return {
                "ok": False,
                "error": {
                    "code": "book_required" if key is None else "book_out_of_scope"
                },
            }
        book = books[key]
        op = active_operation.get(None)
        if direct:
            op = op or secrets.token_hex(16)
            replay = self.team.ledger.operation_result(op)
            if replay:
                return replay
        if self.team and name == "diff" and not params.get("base"):
            params["base"] = self.team.drafts[key].base.version
        if self.team and name == "read" and params.pop("baseline", False):
            from ..scheduler.proposals import FrozenBook

            book = FrozenBook(book.space, book.tenant, key, self.team.drafts[key].base)
        try:
            current = book.load() if self.books is not None else self.current()
            result = execute_tool(book, name, params, current=current)
            if book.load().version != current.version:
                raise VersionConflictError
        except (VersionConflictError, StorageError):
            return {"ok": False, "error": {"code": "stale_book"}}
        if isinstance(result, ResolvedPreview):
            response = self.resolve(key, result, op)
        else:
            response = result
        response["book_id"] = key
        self.events.append(
            Event(
                name=public,
                book_id=key,
                version=current.version,
                evidence=evidence(name, params, response.get("result", {})),
                ok=response["ok"],
                error=response.get("error", {}).get("code"),
            )
        )
        return response

    def tool(self, name: str) -> StructuredTool:
        spec = AGENT_TOOLS[name]
        direct = self.team is not None and name.startswith("preview_")
        public = name.replace("preview_", "edit_") if direct else name

        def invoke(**params):
            return self.invoke(name, public, direct, params)

        schema = spec.model.model_json_schema()
        schema.setdefault("properties", {})["book_id"] = {
            "type": "string",
            "description": "多书必填，单书可省略",
        }
        if self.team and name == "read":
            schema["properties"]["baseline"] = {
                "type": "boolean",
                "description": "只读查询本任务基准，默认读取最新工作副本。",
            }
        if self.team and name == "diff":
            schema["properties"]["base"]["description"] = "默认任务基准。"
        description = (
            "比较任务基准与当前工作副本，按需指定版本与视图。"
            if self.team and name == "diff"
            else spec.description
        )
        if direct:
            description = "成功即写入工作副本。" + description.replace(
                "预览", ""
            ).replace("不会写入。", "").replace("preview_", "edit_")
        return StructuredTool.from_function(
            invoke,
            name=public,
            description=description,
            args_schema=schema,
        )


async def review_book(
    spec: ModelSpec,
    model: BaseChatModel,
    request: str,
    *,
    mode: Literal["report", "repair"] = "report",
    instructions: str = "",
    state: Review,
    saver,
    history=(),
    middleware=(),
    extra_tools=(),
) -> Outcome:
    from ..scheduler.stream import stream_graph

    prompt = f"{SYSTEM}\n实例指令：{instructions}\n任务模式：{mode}。report 仅检查，禁止编辑与应用提案。"
    graph = create_agent(
        model=model,
        tools=[state.tool(name) for name in AGENT_TOOLS] + list(extra_tools),
        system_prompt=prompt,
        checkpointer=saver,
        middleware=[*middleware, model_timeout(spec)],
    )
    from .local_trace import callbacks

    config = {"recursion_limit": MAX_GRAPH_STEPS, "callbacks": callbacks()}
    inputs = {"messages": [*history, {"role": "user", "content": request}]}
    config["configurable"] = {"thread_id": str(saver.run.id)}
    if saver.latest:
        inputs = {"messages": []} if saver.run.reopen else None
    result = await stream_graph(graph, inputs, config, saver)
    messages = result["messages"]
    if not isinstance(messages[-1], AIMessage):
        raise ReviewError("缺少最终答复")
    decision = Decision.model_validate_json(messages[-1].text)
    outcome = Outcome(
        model_id=spec.id,
        base=state.base,
        decision=decision,
        events=state.events,
        plan=state.context.plan,
    )
    return outcome
