import asyncio
import json
import shutil
from decimal import Decimal
from pathlib import Path

import httpx2
import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage

from booklint.agent.models import (
    ConfigurationError,
    ModelSpec,
    create_model,
    load_settings,
)
from booklint.agent.probe import probe, usage


def spec(**options):
    return ModelSpec(id="test", model="test", max_concurrency_per_tenant=1, **options)


@pytest.mark.parametrize(
    "provider",
    ["openai", "anthropic", "deepseek", "google-genai", "ollama", "openai-compatible"],
)
def test_adapters(monkeypatch, provider):
    monkeypatch.setenv("TEST_KEY", "not-real")
    options = {} if provider == "ollama" else {"api_key_env": "TEST_KEY"}
    if provider == "openai-compatible":
        options["base_url"] = "http://localhost:1234/v1"
    assert isinstance(create_model(spec(provider=provider, **options)), BaseChatModel)


def test_settings(tmp_path, monkeypatch):
    path = tmp_path / "settings.toml"
    entry = '[[models]]\nid="a"\nprovider="ollama"\nmodel="test"\nmax_concurrency_per_tenant=1\n'
    path.write_text('default_model="a"\n' + entry + entry.replace('"a"', '"b"'))
    settings = load_settings(tmp_path)
    assert not settings.instructions
    selected = settings.resolve(main="b", compression="a")
    assert selected.subagent.id == selected.main.id == "b"
    assert selected.compression.id == "a"
    with pytest.raises(ConfigurationError):
        settings.resolve(main="gone")
    (tmp_path / "BOOKLINT.md").write_text("custom")
    assert load_settings(tmp_path).instructions == "custom"
    for bad in [
        entry,
        'default_model="a"\n' + entry * 2,
        'default_model="a"\n' + entry + 'api_key="secret"',
        'default_model="a"\n' + entry.replace("=1", "=0"),
    ]:
        path.write_text(bad)
        with pytest.raises(ConfigurationError) as error:
            load_settings(tmp_path)
        assert "secret" not in str(error.value)
    monkeypatch.delenv("TEST_KEY", raising=False)
    with pytest.raises(ConfigurationError):
        create_model(spec(provider="openai", api_key_env="TEST_KEY"))


def test_unknown_usage():
    assert usage(AIMessage(content="ok"), spec(provider="ollama")).input_tokens is None


@pytest.mark.parametrize("invoke_tool", [True, False])
def test_compatible_roundtrip(monkeypatch, invoke_tool):
    requests = []
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")

    async def send(self, request, **kwargs):
        data = json.loads(request.content)
        requests.append((request.url.path, request.headers["Authorization"], data))
        last = data["messages"][-1]
        message = {"role": "assistant", "content": "guessed"}
        reason = "stop"
        if last["role"] == "tool":
            message["content"] = last["content"]
        elif invoke_tool:
            message["tool_calls"] = [
                {
                    "id": "tc1",
                    "type": "function",
                    "function": {"name": "read_test_code", "arguments": "{}"},
                }
            ]
            reason = "tool_calls"
        body = json.dumps(
            {
                "id": "chatcmpl-test",
                "model": "test",
                "object": "chat.completion",
                "created": 1,
                "choices": [{"index": 0, "finish_reason": reason, "message": message}],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                },
            }
        ).encode()
        return httpx2.Response(
            200,
            content=body,
            headers={"Content-Type": "application/json"},
            request=request,
        )

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    model = spec(
        provider="openai-compatible",
        base_url="http://localhost:1234/v1",
        input_usd_per_million=1,
        output_usd_per_million=2,
    )
    report = asyncio.run(probe(model, "custom" if invoke_tool else ""))
    assert report.passed is invoke_tool
    assert len(requests) == len(report.calls) == (2 if invoke_tool else 1)
    assert report.estimated_usd == Decimal("0.00002") * len(requests)
    for path, auth, data in requests:
        assert path == "/v1/chat/completions"
        assert auth == "Bearer local-no-key"
        assert ("custom" in data["messages"][0]["content"]) is invoke_tool
        assert [t["function"]["name"] for t in data["tools"]] == ["read_test_code"]


def test_example_pool(tmp_path):
    example = Path(__file__).resolve().parents[2] / "config" / "settings.example.toml"
    shutil.copyfile(example, tmp_path / "settings.toml")
    assert load_settings(tmp_path).resolve(main="deepseek").main.provider == "deepseek"
