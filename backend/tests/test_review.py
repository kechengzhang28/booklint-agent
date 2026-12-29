"""Scripted model exercises the real graph and CAS, with no network or Java."""

import asyncio
import json

import pytest
from fastapi import HTTPException
from fixtures.epub_factory import Case, make_book
from langchain.agents.middleware import wrap_model_call
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from test_workspace import _MemoryRepository

from booklint import validation
from booklint.agent.models import ModelSpec
from booklint.agent.review import Review, ReviewError, review_book
from booklint.storage import FileStore, VersionConflictError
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
        elif last.name == "check":
            answer = AIMessage(
                content="",
                tool_calls=[
                    dict(name="preview_text", args=edit(self.version), id="edit")
                ],
            )
        else:
            response = json.loads(last.content)
            assert response["ok"], response
            answer = AIMessage(
                content=json.dumps(
                    dict(
                        summary="typo",
                        preview_id=response["preview_id"] if self.accept else None,
                    )
                )
            )
        return ChatResult(generations=[ChatGeneration(message=answer)])


@pytest.fixture
def book(tmp_path, monkeypatch):
    monkeypatch.setattr(validation, "check", lambda data: [])
    data = make_book(Case("typo", "小站", [["他迫不急待地出发了。"]], "", 0, []))
    space = BookWorkspace(FileStore(tmp_path), _MemoryRepository())
    record = space.import_book("test", data)
    return BookContext(space, "test", record.book_id)


@pytest.mark.parametrize(
    "mode,accept", [("repair", True), ("report", False), ("repair", False)]
)
def test_review(book, mode, accept):
    base = book.load().version
    result = asyncio.run(
        review_book(book, MODEL, Script(version=base, accept=accept), "校对", mode=mode)
    )
    assert [event.name for event in result.events] == ["check", "preview_text"]
    assert len(result.calls) == 3
    assert bool(result.version) == accept
    assert book.load().version == (result.version or base)
    assert len(book.space.list_versions("test", book.book_id)) == 1 + int(accept)


def test_report_cannot_save(book):
    base = book.load().version
    with pytest.raises(ReviewError):
        asyncio.run(review_book(book, MODEL, Script(version=base), "只检查"))
    assert book.load().version == base


def test_failed_recheck_and_stale_preview(book, monkeypatch):
    base = book.load().version
    state = Review(book, base, "repair")
    ticket = state.tool("preview_text").invoke(edit(base))["preview_id"]
    with pytest.raises(ReviewError):
        state.save(ticket)
    state.tool("check").invoke({})
    with pytest.raises(ReviewError):
        state.save("forged")
    monkeypatch.setattr(validation, "check", lambda data: [{"level": "ERROR"}])
    with pytest.raises(HTTPException) as exc:
        state.save(ticket)
    assert exc.value.status_code == 422
    assert book.load().version == base
    monkeypatch.setattr(validation, "check", lambda data: [])
    state.save(ticket)
    with pytest.raises(VersionConflictError):
        state.save(ticket)
    assert len(book.space.list_versions("test", book.book_id)) == 2


def test_preview_reuses_resolved_batch_and_validated_candidate(book, monkeypatch):
    from unittest.mock import patch

    from booklint import workspace
    from booklint.tools import agent

    base = book.load().version
    state = Review(book, base, "repair")
    state.tool("check").invoke({})
    checked = []
    monkeypatch.setattr(validation, "check", lambda data: checked.append(data) or [])
    with (
        patch.object(agent, "resolve_batch", wraps=agent.resolve_batch) as resolve,
        patch.object(workspace, "apply_batch", wraps=workspace.apply_batch) as apply,
    ):
        result = state.tool("preview_text").invoke(edit(base))
        assert set(result) == {"ok", "result", "preview_id", "book_id"}
        assert result["result"]["changes"][0]["spine_index"] == 1
        assert "chapter" not in result["result"]["changes"][0]
        state.save(result["preview_id"])
        assert resolve.call_count == apply.call_count == 1
    assert len(checked) == 2
    assert book.space.download_bytes(book.tenant, book.load()) == checked[1]


@pytest.mark.parametrize("eviction", ["restart", "other_preview"])
def test_rebuild_selected_preview(book, eviction):
    from dataclasses import replace

    from booklint.epub import inspect_book

    base = book.load().version
    state = Review(book, base, "repair")
    ticket = state.tool("preview_text").invoke(edit(base))["preview_id"]
    if eviction == "restart":
        state = replace(state, candidate=None)
    else:
        second = edit(base)
        second["changes"][0]["replacement"] = "马上"
        assert state.tool("preview_text").invoke(second)["ok"]
    state.tool("check").invoke({})
    state.save(ticket)
    assert inspect_book(book.load().snapshot)["chapters"][0]["paragraphs"] == [
        "他迫不及待地出发了。"
    ]


def test_candidate_is_scoped_to_book_and_tenant(book):
    from dataclasses import replace

    from booklint.workspace import Candidate

    current = book.load()
    state = Review(book, current.version, "repair")
    result = state.tool("preview_text").invoke(edit(current.version))
    patches = state.proposals[result["preview_id"]].patches()
    cached = state.candidate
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
        result = await review_book(book, MODEL, model, "检查", middleware=[queue])
        assert len(result.calls) == 3
        assert elapsed == 903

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
        asyncio.run(review_book(book, spec, Stalled(version=base), "检查"))
    assert cancelled == [True]
    assert book.load().version == base
