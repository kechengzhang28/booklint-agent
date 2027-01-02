import json
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from pydantic import ValidationError

from booklint.agent import chatgpt_auth as auth
from booklint.agent.chatgpt import Prefix, adapt
from booklint.agent.models import ModelSpec, create_model


def test_plan_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKLINT_PLAN_DIR", str(tmp_path))
    spec = dict(
        id="sol-medium",
        provider="chatgpt",
        model="gpt-6.2-sol",
        max_concurrency_per_tenant=2,
    )
    model = create_model(ModelSpec(**spec))
    assert model.reasoning == {"effort": "medium"}
    assert model.streaming and model.store is False
    for extra in (
        {"base_url": "https://example.org/"},
        {"api_key_env": "OTHER"},
        {"reasoning_effort": "invalid"},
    ):
        with pytest.raises(ValidationError):
            ModelSpec(**spec, **extra)


def test_plan_session(tmp_path, monkeypatch):
    session = auth.Session(tmp_path)
    tokens = dict(
        access_token="one", refresh_token="first", expires_in=1, scope=auth.ACCESS
    )
    monkeypatch.setattr(auth, "authorize", lambda *_: ("client", "user", tokens))
    session.login()
    grants = []

    def refresh(**kwargs):
        grants.append(kwargs)
        return dict(tokens, access_token="two", refresh_token="next", expires_in=1800)

    monkeypatch.setattr(auth, "exchange", refresh)
    with ThreadPoolExecutor(4) as pool:
        assert (
            list(pool.map(lambda _: auth.Session(tmp_path).token(), range(4)))
            == ["two"] * 4
        )
    assert len(grants) == 1 and grants[0]["refresh_token"] == "first"
    assert session.read()["refresh"] == "next"
    monkeypatch.setattr(
        auth.httpx,
        "get",
        lambda *_: httpx.Response(
            200,
            json={"revocation_endpoint": auth.ISSUER + "/revoke"},
            request=httpx.Request("GET", auth.ISSUER),
        ),
    )

    def revoke(url, data, timeout):
        assert data["token"] == "next"
        return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr(auth.httpx, "post", revoke)
    session.logout()
    assert set(session.read()) == {"host"}
    with pytest.raises(auth.PlanError):
        session.token()


def test_denied_scope(tmp_path):
    session = auth.Session(tmp_path)
    with pytest.raises(auth.PlanError):
        session.update({}, dict(scope="openid"))
    assert not session.path.exists()


def test_wire_and_local_capture(monkeypatch, tmp_path):
    from booklint.agent import local_trace

    trace = tmp_path / "capture.jsonl"
    monkeypatch.setattr(local_trace, "TRACE_FILE", trace)
    monkeypatch.setenv("BOOKLINT_EVAL_CAPTURE", "enabled")
    p = Prefix()
    payload = {
        "input": [{"role": "system", "content": "private string"}],
        "tools": [{"type": "function", "name": "read"}],
        "stream": True,
        "store": False,
    }

    def request():
        return adapt(
            httpx.Request("POST", auth.API + "/responses", json=payload),
            "fake-credential",
            p,
        )

    body = json.loads(request().content)
    assert body["input"][0]["role"] == "developer"
    assert body["tools"][0]["tools"] == payload["tools"]
    payload["input"].append({"type": "function_call", "name": "read"})
    assert json.loads(request().content)["input"][1]["namespace"] == "booklint"
    payload["input"][0]["content"] = "changed"
    payload["tools"][0]["name"] = "diff"
    request()
    rows = trace.read_text("utf8")
    assert "private string" not in rows and "fake-credential" not in rows
    details = [json.loads(line)["data"] for line in rows.splitlines()]
    assert [r["common"] for r in details] == [0, 1, 0]
    assert [r["options_unchanged"] for r in details] == [None, True, False]
    with pytest.raises(auth.PlanError):
        adapt(httpx.Request("POST", "https://example.org/"), "fake", p)
