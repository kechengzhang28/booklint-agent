"""Scripted model exercises the real graph and CAS, with no network or Java."""

import asyncio
import json

import pytest
from fastapi import HTTPException
from fixtures.epub_factory import Case, make_book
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
