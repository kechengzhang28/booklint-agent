"""Scheduled review graph. Only the host can publish the working snapshot."""

import secrets
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field, create_model

from ..storage import StorageError, VersionConflictError
from ..tools.agent import AGENT_TOOLS, READ_NAMES, execute_tool
from ..tools.comparison import DiffArgs
from ..tools.read import ReadArgs
from ..tools.revisions import Batch, BookContext, ResolvedPreview, Version
from .context import Context
from .models import ModelSpec, model_timeout
from .prompts import DELEGATION, PERMISSIONS, SYSTEM

if TYPE_CHECKING:
    from ..scheduler.team import Team

active_operation: ContextVar[str] = ContextVar("active_operation")
MAX_GRAPH_STEPS = 512


class BookTarget(BaseModel):
    book_id: str | None = Field(None, description="多书必填，单书可省略")


class DraftRead(ReadArgs, BookTarget):
    baseline: bool = Field(False, description="读取任务基准，默认读取最新工作副本。")


class DraftDiff(DiffArgs, BookTarget):
    base: Version | None = Field(None, description="默认任务基准。")


# The EPUB kernel validates operation arguments after the scheduler binds the book.
BOOK_ARGS = {
    name: create_model(f"Book{spec.model.__name__}", __base__=(spec.model, BookTarget))
    for name, spec in AGENT_TOOLS.items()
}
DRAFT_ARGS = {**BOOK_ARGS, "read": DraftRead, "diff": DraftDiff}


class Decision(BaseModel):
    """Stable shape for existing session history and exports."""

    summary: str = Field(min_length=1, pattern=r"\S")


class Event(BaseModel):
    name: str
    ok: bool
    error: str | None = None
    book_id: str | None = None
    version: str | None = None
    evidence: dict = Field(default_factory=dict)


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
            path=result.get("path", args.get("path")),
            baseline=args.get("baseline", False),
            revision=args.get("revision", 0),
            chapter=args.get("spine_index"),
            start=args.get("start", 1),
            column=args.get("column", 0),
            count=len(result.get("items", [])),
        )
    if name == "search":
        data.update(
            path=args.get("path"),
            chapter=args.get("spine_index"),
            hits=result.get("total"),
            scanned=result.pop("scanned", None),
            query=args.get("query"),
            scope=args.get("scope", "content"),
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
        baseline = (
            self.team is not None and name == "read" and params.pop("baseline", False)
        )
        if baseline:
            from ..scheduler.proposals import FrozenBook

            book = FrozenBook(book.space, book.tenant, key, self.team.drafts[key].base)
        try:
            revision = (
                self.team.drafts[key].revision
                if self.team and not baseline
                else getattr(book, "revision", 0)
            )
            current = book.load() if self.books is not None else self.current()
            result = execute_tool(book, name, params, current=current)
            if book.load().version != current.version:
                raise VersionConflictError
        except (VersionConflictError, StorageError):
            self.events.append(
                Event(name=public, book_id=key, ok=False, error="stale_book")
            )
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
                evidence=evidence(
                    name,
                    params | {"baseline": baseline, "revision": revision},
                    response.get("result", {}),
                ),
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

        model = (DRAFT_ARGS if self.team else BOOK_ARGS)[name]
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
            args_schema=model.model_json_schema(),
        )


def parent_tools(state: Review, mode: str, extra_tools):
    names = AGENT_TOOLS if mode == "repair" else READ_NAMES
    return [state.tool(name) for name in names] + [
        tool
        for tool in extra_tools
        if mode == "repair" or tool.name != "apply_proposal"
    ]


async def review_book(
    spec: ModelSpec,
    model: BaseChatModel,
    request: str,
    *,
    mode: Literal["report", "repair"] = "report",
    max_children: int,
    instructions: str = "",
    state: Review,
    saver,
    history=(),
    middleware=(),
    extra_tools=(),
) -> Outcome:
    from ..scheduler.stream import stream_graph

    prompt = (
        f"{SYSTEM}\n实例指令：{instructions}\n任务模式：{mode}。{PERMISSIONS[mode]}"
    )
    prompt += "\n" + DELEGATION.format(max_children=max_children)
    graph = create_agent(
        model=model,
        tools=parent_tools(state, mode, extra_tools),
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
    decision = Decision(summary=messages[-1].text)
    outcome = Outcome(
        model_id=spec.id,
        base=state.base,
        decision=decision,
        events=state.events,
        plan=state.context.plan,
    )
    return outcome
