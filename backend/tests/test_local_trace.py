import json
from uuid import uuid4

import httpx
import httpx2
import openai
from google.genai.errors import ClientError, ServerError
from langchain_google_genai.chat_models import GoogleAPIError, GoogleRateLimitError

from booklint.agent import local_trace


def _setup_trace(monkeypatch, tmp_path):
    path = tmp_path / "trace.jsonl"
    monkeypatch.setattr(local_trace, "TRACE_FILE", path)
    handler = local_trace.LocalTrace()
    return path, handler


def test_google_503_error_records_diagnostics_without_leaking_payload(
    monkeypatch, tmp_path
):
    path, handler = _setup_trace(monkeypatch, tmp_path)
    request = httpx.Request(
        "POST",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini:generateContent",
        headers={
            "authorization": "Bearer request-secret-token-123",
            "x-goog-api-key": "AIzaSyRequestHeaderSecret999",
        },
        json={"contents": [{"parts": [{"text": "Private manuscript paragraph"}]}]},
    )
    body = {
        "error": {
            "code": 503,
            "message": "Overloaded while processing Private manuscript paragraph",
            "status": "UNAVAILABLE",
            "raw_debug": "internal-upstream-dump",
        }
    }
    response = httpx.Response(
        503,
        request=request,
        headers={
            "x-request-id": "req-503-xyz",
            "set-cookie": "session=secret-cookie-value",
        },
        json=body,
    )
    cause = ServerError(503, body, response)
    try:
        raise GoogleAPIError(503, body, response) from cause
    except GoogleAPIError as exc:
        error = exc

    run_id = uuid4()
    parent_id = uuid4()
    handler.on_llm_error(
        error,
        run_id=run_id,
        parent_run_id=parent_id,
        name="ChatGoogleGenerativeAI",
        tags=["main"],
    )

    raw = path.read_text("utf8")
    for forbidden in (
        "request-secret-token-123",
        "AIzaSyRequestHeaderSecret999",
        "Private manuscript paragraph",
        "internal-upstream-dump",
        "secret-cookie-value",
        "Overloaded while processing",
    ):
        assert forbidden not in raw

    rows = list(local_trace.records(path))
    assert len(rows) == 1
    row = rows[0]
    assert row["event"] == "model.error"
    assert row["run"] == str(run_id)
    assert row["parent"] == str(parent_id)
    assert row["name"] == "ChatGoogleGenerativeAI"
    assert row["tags"] == ["main"]
    assert row["data"] == {
        "error_type": "GoogleAPIError",
        "cause_type": "ServerError",
        "http_status": 503,
        "provider_code": "UNAVAILABLE",
        "request_id": "req-503-xyz",
    }


def test_google_429_records_quota_dimensions_and_retry_delay(monkeypatch, tmp_path):
    path, handler = _setup_trace(monkeypatch, tmp_path)
    request = httpx.Request(
        "POST",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini:generateContent",
        headers={"x-goog-api-key": "AIzaSySecretKeyFor429Test"},
        json={"contents": [{"parts": [{"text": "Confidential chapter draft"}]}]},
    )
    body = {
        "error": {
            "code": 429,
            "message": "Quota exceeded for Confidential chapter draft",
            "status": "RESOURCE_EXHAUSTED",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [
                        {
                            "quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests",
                            "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                            "subject": "project:private-billing-account",
                            "description": "Sensitive free-text quota note",
                        }
                    ],
                },
                {
                    "@type": "type.googleapis.com/google.rpc.RetryInfo",
                    "retryDelay": "34.5s",
                },
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": "RATE_LIMIT_EXCEEDED",
                    "domain": "googleapis.com",
                    "metadata": {
                        "quota_limit": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                        "extra_untrusted": "must-not-be-recorded",
                    },
                },
            ],
        }
    }
    response = httpx.Response(429, request=request, json=body)
    cause = ClientError(429, body, response)
    try:
        raise GoogleRateLimitError(
            f"Error calling model 'gemini' (RESOURCE_EXHAUSTED): {cause}"
        ) from cause
    except GoogleRateLimitError as exc:
        error = exc

    run_id = uuid4()
    handler.on_llm_error(error, run_id=run_id)

    raw = path.read_text("utf8")
    for forbidden in (
        "AIzaSySecretKeyFor429Test",
        "Confidential chapter draft",
        "private-billing-account",
        "Sensitive free-text quota note",
        "must-not-be-recorded",
        "Quota exceeded for",
    ):
        assert forbidden not in raw

    [row] = list(local_trace.records(path))
    assert row["run"] == str(run_id)
    assert row["data"] == {
        "error_type": "GoogleRateLimitError",
        "cause_type": "ClientError",
        "http_status": 429,
        "provider_code": "RESOURCE_EXHAUSTED",
        "provider_reason": "RATE_LIMIT_EXCEEDED",
        "rate_limit": {
            "quota_ids": ["GenerateRequestsPerDayPerProjectPerModel-FreeTier"],
            "quota_metrics": [
                "generativelanguage.googleapis.com/generate_content_free_tier_requests"
            ],
        },
        "retry_after_seconds": 34.5,
    }


def test_bare_429_does_not_infer_rate_limit_or_retry_delay(monkeypatch, tmp_path):
    path, handler = _setup_trace(monkeypatch, tmp_path)
    body = {
        "error": {
            "code": 429,
            "message": "Too many requests",
            "status": "RESOURCE_EXHAUSTED",
        }
    }
    response = httpx.Response(
        429,
        headers={"x-ratelimit-remaining-requests": "15"},
        json=body,
    )
    cause = ClientError(429, body, response)
    try:
        raise GoogleRateLimitError("rate limited") from cause
    except GoogleRateLimitError as exc:
        error = exc

    handler.on_llm_error(error, run_id=uuid4())
    [row] = list(local_trace.records(path))
    assert row["data"] == {
        "error_type": "GoogleRateLimitError",
        "cause_type": "ClientError",
        "http_status": 429,
        "provider_code": "RESOURCE_EXHAUSTED",
    }


def test_openai_429_extracts_headers_and_scrubs_env_secrets(monkeypatch, tmp_path):
    path, handler = _setup_trace(monkeypatch, tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-secret-token-777")
    request = httpx2.Request(
        "POST",
        "https://api.openai.com/v1/chat/completions",
        headers={"authorization": "Bearer sk-env-secret-token-777"},
        content=json.dumps({"messages": [{"role": "user", "content": "Book body"}]}),
    )
    body = {
        "error": {
            "message": "Rate limit reached on Book body",
            "type": "tokens",
            "code": "rate_limit_exceeded",
        }
    }
    response = httpx2.Response(
        429,
        request=request,
        headers={
            "retry-after-ms": "1500",
            "x-ratelimit-remaining-tokens": "0",
            "x-ratelimit-remaining-requests": "42",
            "x-request-id": "req-sk-env-secret-token-777",
        },
        json=body,
    )
    error = openai.RateLimitError(
        "Rate limit reached", response=response, body=body["error"]
    )

    handler.on_llm_error(error, run_id=uuid4())
    raw = path.read_text("utf8")
    assert "sk-env-secret-token-777" not in raw
    assert "Book body" not in raw
    assert "Rate limit reached" not in raw

    [row] = list(local_trace.records(path))
    assert row["data"] == {
        "error_type": "RateLimitError",
        "http_status": 429,
        "provider_code": "rate_limit_exceeded",
        "rate_limit": {"dimensions": ["tokens"]},
        "retry_after_seconds": 1.5,
        "request_id": "req-[redacted]",
    }


def test_reset_header_and_http_date_retry_after():
    reset_response = httpx.Response(
        429,
        headers={
            "x-ratelimit-remaining-requests": "0",
            "x-ratelimit-reset-requests": "1m30s",
        },
    )
    reset_error = httpx.HTTPStatusError(
        "429",
        request=httpx.Request("POST", "https://example.test/v1/chat"),
        response=reset_response,
    )
    assert local_trace.extract_model_error(reset_error) == {
        "error_type": "HTTPStatusError",
        "http_status": 429,
        "rate_limit": {"dimensions": ["requests"]},
        "retry_after_seconds": 90.0,
    }

    date_response = httpx.Response(
        503,
        headers={"retry-after": "Sat, 02 Jan 2027 00:01:00 GMT"},
    )
    date_error = httpx.HTTPStatusError(
        "503",
        request=httpx.Request("POST", "https://example.test/v1/chat"),
        response=date_response,
    )
    # 2027-01-02T00:00:15Z -> 45s until 00:01:00Z
    assert local_trace.extract_model_error(date_error, now=1798848015.0) == {
        "error_type": "HTTPStatusError",
        "http_status": 503,
        "retry_after_seconds": 45.0,
    }


def test_error_without_status_code_records_only_safe_class_name(monkeypatch, tmp_path):
    path, handler = _setup_trace(monkeypatch, tmp_path)
    run_id = uuid4()
    handler.on_llm_error(
        RuntimeError("Bearer secret-token-abc Private manuscript sentence"),
        run_id=run_id,
    )
    handler.on_llm_error(
        GoogleRateLimitError("No upstream response attached"),
        run_id=uuid4(),
    )

    raw = path.read_text("utf8")
    assert "secret-token-abc" not in raw
    assert "Private manuscript sentence" not in raw
    assert "No upstream response attached" not in raw

    rows = list(local_trace.records(path))
    assert rows[0]["run"] == str(run_id)
    assert rows[0]["data"] == {"error_type": "RuntimeError"}
    assert rows[1]["data"] == {"error_type": "GoogleRateLimitError"}


def test_empty_retry_delay_dict_and_streaming_error_list():
    response = httpx.Response(
        503,
        json=[
            {
                "error": {
                    "code": 503,
                    "status": "UNAVAILABLE",
                    "details": [
                        {
                            "@type": "type.googleapis.com/google.rpc.RetryInfo",
                            "retryDelay": {},
                        }
                    ],
                }
            }
        ],
    )
    error = httpx.HTTPStatusError(
        "503",
        request=httpx.Request("POST", "https://example.test/v1beta/stream"),
        response=response,
    )
    assert local_trace.extract_model_error(error) == {
        "error_type": "HTTPStatusError",
        "http_status": 503,
        "provider_code": "UNAVAILABLE",
    }
