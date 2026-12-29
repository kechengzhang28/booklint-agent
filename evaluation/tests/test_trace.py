import json
from uuid import uuid4

import pytest
from booklint.agent import local_trace
from booklint_eval.config import source
from booklint_eval.scenarios import observe
from booklint_eval.semantic import suggest


@pytest.mark.parametrize("level", ["minimal", "standard", "full"])
def test_callback_levels(monkeypatch, tmp_path, level):
    path = tmp_path / "events.jsonl"
    monkeypatch.setenv("BOOKLINT_EVAL_CAPTURE", level)
    monkeypatch.setenv("TEST_API_KEY", "sample-sensitive-token")
    monkeypatch.setattr(local_trace, "TRACE_FILE", path)
    for handler in local_trace.callbacks():
        handler.on_chat_model_start({}, ["hidden-model-context"], run_id=uuid4())
        handler.on_tool_start(
            {"name": "search"}, "sample-sensitive-token", run_id=uuid4()
        )
    if level == "minimal":
        assert not path.exists()
        return
    text = path.read_text()
    assert ("hidden-model-context" in text) == (level == "full")
    assert "sample-sensitive-token" not in text
    assert json.loads(text.splitlines()[1])["name"] == "search"


def test_semantic_suggestion(monkeypatch):
    def fake(model, prompt):
        return json.dumps(
            {"path": "EPUB/chapter-1.xhtml", "original": "林禾", "injected": "林和"}
        ), {}

    monkeypatch.setattr("booklint_eval.semantic.invoke", fake)
    proposals, _ = suggest(source("station").read_bytes(), {})
    assert proposals[0][2] == "林和"


def test_scenario_question_no_response(tmp_path):
    class Stub:
        def __init__(self):
            self.cfg = {"user": {"strategy": "no_response"}}

        def snapshot(self):
            return [
                {
                    "id": "r",
                    "status": "waiting",
                    "book_ids": [],
                    "questions": [{"question": "q", "id": "q1"}],
                }
            ]

        def cancel(self, run):
            return type("Response", (), {"status_code": 200})()

    state = {"run": "r", "questions": 0}
    assert (
        observe(Stub(), "B3", tmp_path, state, float("inf"), tmp_path / "stop")
        == "completed"
    )
    assert state["questions"] == 1 and state["stop_code"] == 200
