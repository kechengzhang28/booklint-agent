import json
from uuid import uuid4

import pytest
from booklint.agent import local_trace as trace


def test_dictionary(tmp_path, monkeypatch):
    p = tmp_path / "trace.jsonl"
    monkeypatch.setattr(trace, "TRACE_FILE", p)
    m = {"content": "abc", "type": "human", "password": "sensitive"}
    for _ in range(2):
        h = trace.LocalTrace()
        h.on_chat_model_start({}, [[m, m]], run_id=uuid4())
        h.on_chain_start({}, {"context": "not saved"}, run_id=uuid4())
    assert len(p.read_text().splitlines()) == 5
    assert "sensitive" not in p.read_text() and "not saved" not in p.read_text()
    rows = list(trace.records(p))
    assert rows[0]["data"] == rows[2]["data"] and len(rows[0]["data"][0]) == 2
    p.write_text(json.dumps({"event": "model.start", "message_ids": [[3]]}))
    with pytest.raises(KeyError):
        list(trace.records(p))
