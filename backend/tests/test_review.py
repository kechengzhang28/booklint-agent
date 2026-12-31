"""Scripted model exercises the real graph and CAS, with no network or Java."""

import asyncio
import json

import pytest
from fixtures.epub_factory import Case, make_book
from langchain.agents import create_agent
from langchain.agents.middleware import wrap_model_call
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_workspace import _MemoryRepository

from booklint import validation
from booklint.agent.models import ModelSpec, model_timeout
from booklint.agent.review import Review
from booklint.storage import FileStore
from booklint.tools.revisions import BookContext
from booklint.workspace import BookWorkspace

MODEL = ModelSpec(
    id="script", provider="ollama", model="script", max_concurrency_per_tenant=1
)


def edit(version):
    return {
        "expected_version": version,
        "changes": [
            {
                "spine_index": 1,
                "paragraph": 1,
                "original": "迫不急待",
                "replacement": "迫不及待",
            }
        ],
    }


class Script(BaseChatModel):
    version: str
    accept: bool = True

    @property
    def _llm_type(self):
        return "script"

    def bind_tools(self, tools, **kwargs):
        assert "commit_edits" not in {tool.name for tool in tools}
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        last = messages[-1]
        if last.type == "human":
            answer = AIMessage(
                content="", tool_calls=[dict(name="check", args={}, id="check")]
            )
        elif last.name == "check" and self.accept:
            answer = AIMessage(
                content="",
                tool_calls=[dict(name="edit_text", args=edit(self.version), id="edit")],
            )
        else:
            if last.name == "edit_text" and last.status == "error":
                # A scripted out-of-catalog call is rejected by LangChain before dispatch.
                assert (
                    "edit_text" in last.text and "任务模式：report" in messages[0].text
                )
                return ChatResult(
                    generations=[ChatGeneration(message=AIMessage(content="typo"))]
                )
            response = json.loads(last.content)
            assert response["ok"] or response["error"]["code"] == "report_only", (
                response
            )
            answer = AIMessage(content="typo")
        return ChatResult(generations=[ChatGeneration(message=answer)])


@pytest.fixture
def book(tmp_path, monkeypatch):
    monkeypatch.setattr(validation, "check", lambda data: [])
    data = make_book(Case("typo", "小站", [["他迫不急待地出发了。"]], "", 0, []))
    space = BookWorkspace(FileStore(tmp_path), _MemoryRepository())
    record = space.import_book("test", data)
    return BookContext(space, "test", record.book_id)


def test_child_preview_is_readonly(book):
    base = book.load().version
    state = Review(book, base)
    result = state.tool("preview_text").invoke(edit(base))
    assert result["proposal_id"] in state.proposals
    assert result["result"]["changes"][0]["spine_index"] == 1
    assert book.load().version == base
    assert not hasattr(state, "save")


def test_candidate_is_scoped_to_book_and_tenant(book):
    from dataclasses import replace

    from booklint.workspace import Candidate

    current = book.load()
    state = Review(book, current.version, "repair")
    result = state.tool("preview_text").invoke(edit(current.version))
    patches = state.proposals[result["proposal_id"]].patches()
    cached = Candidate.prepare(current, patches)
    assert Candidate.prepare(current, patches, cached) is cached
    for key in ("tenant_id", "book_id"):
        record = replace(current.record, **{key: "other"})
        assert (
            Candidate.prepare(replace(current, record=record), patches, cached)
            is not cached
        )


def test_queue_time_does_not_spend_model_or_run_budget(book, monkeypatch):
    async def run():
        loop = asyncio.get_running_loop()
        now = loop.time
        elapsed = 0
        monkeypatch.setattr(loop, "time", lambda: now() + elapsed)

        @wrap_model_call
        async def queue(request, handler):
            nonlocal elapsed
            elapsed += 301
            await asyncio.sleep(0.001)
            return await handler(request)

        model = Script(version=book.load().version, accept=False)
        state = Review(book, book.load().version)
        graph = create_agent(
            model,
            tools=[state.tool("check"), state.tool("preview_text")],
            middleware=[queue, model_timeout(MODEL)],
        )
        result = await graph.ainvoke({"messages": [("user", "检查")]})
        assert len(result["messages"]) == 4
        assert elapsed == 602

    asyncio.run(run())


def test_model_call_timeout_cancels_stalled_request(book):
    cancelled = []

    class Stalled(Script):
        async def _agenerate(self, messages, **kwargs):
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled.append(True)
                raise
            raise AssertionError("model timeout not enforced")

    spec = MODEL.model_copy(update={"request_timeout_seconds": 1})
    base = book.load().version
    with pytest.raises(TimeoutError):
        graph = create_agent(Stalled(version=base), middleware=[model_timeout(spec)])
        asyncio.run(graph.ainvoke({"messages": [("user", "检查")]}))
    assert cancelled == [True]
    assert book.load().version == base


def test_role_specific_book_schemas():
    from booklint.agent.review import BOOK_ARGS, DRAFT_ARGS
    from booklint.tools.read import ReadArgs

    assert "book_id" not in ReadArgs.model_fields
    for model in BOOK_ARGS.values():
        assert not model.model_fields["book_id"].is_required()
        assert "baseline" not in model.model_fields
    assert DRAFT_ARGS["read"].model_fields["baseline"].default is False
    assert "任务基准" in DRAFT_ARGS["diff"].model_fields["base"].description
