"""Opt-in local callback for disposable evaluation workers."""

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Lock
from time import time

from langchain_core.callbacks import BaseCallbackHandler

LOCK = Lock()
SECRET = re.compile(r"(?i)(?:api[_-]?key|authorization|password|secret|access_token)")
MAX_CAUSE_DEPTH = 8
MAX_TOKEN_LENGTH = 160
MAX_RATE_LIMIT_ITEMS = 8
HTTP_STATUS_MIN = 100
HTTP_STATUS_MAX = 599
SAFE_TOKEN = re.compile(r"^[A-Za-z0-9._:/-]+$")
DURATION_RE = re.compile(r"^(?:\d+(?:\.\d+)?(?:ms|s|m|h))+$")
DURATION_PART_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h)")
DURATION_UNITS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
EXPLICIT_RATE_LIMIT_TYPES = frozenset(
    {"requests", "tokens", "input_tokens", "output_tokens"}
)
RATE_LIMIT_HEADERS = (
    ("requests", "x-ratelimit-remaining-requests", "x-ratelimit-reset-requests"),
    ("tokens", "x-ratelimit-remaining-tokens", "x-ratelimit-reset-tokens"),
    (
        "requests",
        "anthropic-ratelimit-requests-remaining",
        "anthropic-ratelimit-requests-reset",
    ),
    (
        "tokens",
        "anthropic-ratelimit-tokens-remaining",
        "anthropic-ratelimit-tokens-reset",
    ),
    (
        "input_tokens",
        "anthropic-ratelimit-input-tokens-remaining",
        "anthropic-ratelimit-input-tokens-reset",
    ),
    (
        "output_tokens",
        "anthropic-ratelimit-output-tokens-remaining",
        "anthropic-ratelimit-output-tokens-reset",
    ),
)
ALLOWED_RESPONSE_HEADERS = frozenset(
    {
        "retry-after",
        "retry-after-ms",
        "x-request-id",
        "request-id",
        *(
            header
            for _, remaining, reset in RATE_LIMIT_HEADERS
            for header in (remaining, reset)
        ),
    }
)


@dataclass
class ModelErrorDiagnostics:
    error_type: str
    cause_type: str | None = None
    http_status: int | None = None
    provider_code: str | None = None
    provider_reason: str | None = None
    retry_after_seconds: float | None = None
    request_id: str | None = None
    quota_ids: list[str] = field(default_factory=list)
    quota_metrics: list[str] = field(default_factory=list)
    dimensions: list[str] = field(default_factory=list)

    def to_record(self) -> dict[str, object]:
        payload: dict[str, object] = {"error_type": self.error_type}
        if self.cause_type:
            payload["cause_type"] = self.cause_type
        if self.http_status is not None:
            payload["http_status"] = self.http_status
        if self.provider_code:
            payload["provider_code"] = self.provider_code
        if self.provider_reason and self.provider_reason != self.provider_code:
            payload["provider_reason"] = self.provider_reason
        rate_limit: dict[str, list[str]] = {}
        if self.quota_ids:
            rate_limit["quota_ids"] = self.quota_ids
        if self.quota_metrics:
            rate_limit["quota_metrics"] = self.quota_metrics
        if self.dimensions:
            rate_limit["dimensions"] = self.dimensions
        if rate_limit:
            payload["rate_limit"] = rate_limit
        if self.retry_after_seconds is not None:
            payload["retry_after_seconds"] = self.retry_after_seconds
        if self.request_id:
            payload["request_id"] = self.request_id
        return payload


def _safe_token(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    token = value.strip()
    if not token or len(token) > MAX_TOKEN_LENGTH or not SAFE_TOKEN.fullmatch(token):
        return None
    return token


def _provider_code_token(value: object, http_status: int | None) -> str | None:
    token = _safe_token(value)
    if token is None:
        return None
    if http_status is not None and token == str(http_status):
        return None
    return token


def _http_status(value: object) -> int | None:
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and HTTP_STATUS_MIN <= value <= HTTP_STATUS_MAX
    ):
        return value
    return None


def _add_unique(items: list[str], value: object) -> None:
    token = _safe_token(value)
    if token and token not in items and len(items) < MAX_RATE_LIMIT_ITEMS:
        items.append(token)


def _finite_non_negative(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        raw: int | float | str = value
    elif isinstance(value, str):
        raw = value.strip()
    else:
        return None
    try:
        number = float(raw)
    except (ValueError, OverflowError):
        return None
    return round(number, 3) if math.isfinite(number) and number >= 0 else None


def _parse_duration(value: object) -> float | None:
    if isinstance(value, dict):
        if "seconds" not in value and "nanos" not in value:
            return None
        seconds = _finite_non_negative(value.get("seconds", 0))
        nanos = _finite_non_negative(value.get("nanos", 0))
        if seconds is None or nanos is None:
            return None
        total = seconds + nanos / 1_000_000_000
        return round(total, 3) if math.isfinite(total) else None
    if isinstance(value, (int, float)):
        return _finite_non_negative(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not DURATION_RE.fullmatch(text):
        return None
    total = sum(
        float(amount) * DURATION_UNITS[unit]
        for amount, unit in DURATION_PART_RE.findall(text)
    )
    return round(total, 3) if math.isfinite(total) else None


def _seconds_until(dt: datetime, now: float) -> float | None:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    try:
        delta = max(0.0, dt.timestamp() - now)
    except (OverflowError, OSError, ValueError):
        return None
    return round(delta, 3) if math.isfinite(delta) else None


def _parse_retry_after_header(value: str, now: float) -> float | None:
    seconds = _finite_non_negative(value)
    if seconds is not None:
        return seconds
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return _seconds_until(dt, now)


def _parse_reset_header(value: str, now: float) -> float | None:
    duration = _parse_duration(value)
    if duration is not None:
        return duration
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return _seconds_until(dt, now)


def _iter_exception_chain(error: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while (
        current is not None and id(current) not in seen and len(chain) < MAX_CAUSE_DEPTH
    ):
        seen.add(id(current))
        chain.append(current)
        if current.__cause__ is not None:
            current = current.__cause__
        elif not getattr(current, "__suppress_context__", False):
            current = current.__context__
        else:
            current = None
    return chain


def _error_payload(raw: object) -> dict[str, object] | None:
    if isinstance(raw, list) and len(raw) == 1:
        raw = raw[0]
    if not isinstance(raw, dict):
        return None
    nested = raw.get("error")
    return nested if isinstance(nested, dict) else raw


def _response_payload(response: object) -> dict[str, object] | None:
    reader = getattr(response, "json", None)
    if not callable(reader):
        return None
    try:
        return _error_payload(reader())
    except Exception:
        # Third-party response.json() can raise codec LookupError, DecodingError, stream, or OS errors.
        return None


def _allowed_headers(response: object) -> dict[str, str]:
    raw = getattr(response, "headers", None)
    if raw is None or not hasattr(raw, "items"):
        return {}
    headers: dict[str, str] = {}
    for key, value in raw.items():
        if isinstance(key, str) and isinstance(value, str):
            lower = key.lower()
            if lower in ALLOWED_RESPONSE_HEADERS:
                headers[lower] = value.strip()
    return headers


def _extract_google_error_info(
    item: dict[str, object], diag: ModelErrorDiagnostics
) -> None:
    reason = _safe_token(item.get("reason"))
    if reason:
        if diag.provider_code is None:
            diag.provider_code = reason
        elif diag.provider_reason is None and reason != diag.provider_code:
            diag.provider_reason = reason
    metadata = item.get("metadata")
    if isinstance(metadata, dict):
        _add_unique(diag.quota_ids, metadata.get("quota_limit"))
        _add_unique(diag.quota_metrics, metadata.get("quota_metric"))


def _extract_google_quota_failure(
    item: dict[str, object], diag: ModelErrorDiagnostics
) -> None:
    violations = item.get("violations")
    if not isinstance(violations, list):
        return
    # Never copy subject or description: they may carry project IDs or free text.
    for violation in violations:
        if isinstance(violation, dict):
            _add_unique(diag.quota_ids, violation.get("quotaId"))
            _add_unique(diag.quota_metrics, violation.get("quotaMetric"))


def _extract_google_rpc_details(details: object, diag: ModelErrorDiagnostics) -> None:
    if not isinstance(details, list):
        return
    for item in details:
        if not isinstance(item, dict):
            continue
        detail_type = item.get("@type")
        if not isinstance(detail_type, str):
            continue
        if detail_type.endswith("google.rpc.ErrorInfo"):
            _extract_google_error_info(item, diag)
        elif detail_type.endswith("google.rpc.QuotaFailure"):
            _extract_google_quota_failure(item, diag)
        elif (
            detail_type.endswith("google.rpc.RetryInfo")
            and diag.retry_after_seconds is None
        ):
            diag.retry_after_seconds = _parse_duration(item.get("retryDelay"))


def _extract_payload(payload: dict[str, object], diag: ModelErrorDiagnostics) -> None:
    if diag.http_status is None:
        diag.http_status = _http_status(payload.get("code"))
    details = payload.get("details")
    anthropic_code = details.get("error_code") if isinstance(details, dict) else None
    if diag.provider_code is None:
        for candidate in (
            anthropic_code,
            payload.get("code"),
            payload.get("status"),
            payload.get("type"),
        ):
            token = _provider_code_token(candidate, diag.http_status)
            if token:
                diag.provider_code = token
                break
    _extract_google_rpc_details(details, diag)
    error_type = _safe_token(payload.get("type"))
    if diag.http_status == 429 and error_type in EXPLICIT_RATE_LIMIT_TYPES:
        _add_unique(diag.dimensions, error_type)


def _extract_rate_limit_headers(
    headers: dict[str, str], diag: ModelErrorDiagnostics, *, now: float
) -> None:
    if diag.http_status != 429:
        return
    reset_candidates: list[float] = []
    for dimension, remaining_key, reset_key in RATE_LIMIT_HEADERS:
        if headers.get(remaining_key) != "0":
            continue
        _add_unique(diag.dimensions, dimension)
        if diag.retry_after_seconds is None and reset_key in headers:
            reset_seconds = _parse_reset_header(headers[reset_key], now)
            if reset_seconds is not None:
                reset_candidates.append(reset_seconds)
    if diag.retry_after_seconds is None and reset_candidates:
        diag.retry_after_seconds = max(reset_candidates)


def _extract_headers(
    headers: dict[str, str], diag: ModelErrorDiagnostics, *, now: float
) -> None:
    if diag.request_id is None:
        diag.request_id = _safe_token(headers.get("x-request-id")) or _safe_token(
            headers.get("request-id")
        )
    if diag.retry_after_seconds is None and "retry-after-ms" in headers:
        ms = _finite_non_negative(headers["retry-after-ms"])
        if ms is not None:
            diag.retry_after_seconds = round(ms / 1000.0, 3)
    if diag.retry_after_seconds is None and "retry-after" in headers:
        diag.retry_after_seconds = _parse_retry_after_header(
            headers["retry-after"], now
        )
    _extract_rate_limit_headers(headers, diag, now=now)


def _extract_exception_fields(
    exc: BaseException, diag: ModelErrorDiagnostics, *, now: float
) -> None:
    # Only read allowlisted metadata; never touch error messages, requests, or raw bodies.
    response = getattr(exc, "response", None)
    if diag.http_status is None:
        for candidate in (
            getattr(exc, "status_code", None),
            getattr(exc, "code", None),
            getattr(response, "status_code", None),
            getattr(response, "status", None),
        ):
            status = _http_status(candidate)
            if status is not None:
                diag.http_status = status
                break
    if diag.request_id is None:
        diag.request_id = _safe_token(getattr(exc, "request_id", None))
    if diag.provider_code is None:
        for candidate in (
            getattr(exc, "error_code", None),
            getattr(exc, "code", None),
            getattr(exc, "status", None),
            getattr(exc, "type", None),
        ):
            token = _provider_code_token(candidate, diag.http_status)
            if token:
                diag.provider_code = token
                break
    payload = (
        _error_payload(getattr(exc, "details", None))
        or _error_payload(getattr(exc, "body", None))
        or _response_payload(response)
    )
    if payload is not None:
        _extract_payload(payload, diag)
    exc_type = _safe_token(getattr(exc, "type", None))
    if diag.http_status == 429 and exc_type in EXPLICIT_RATE_LIMIT_TYPES:
        _add_unique(diag.dimensions, exc_type)
    headers = _allowed_headers(response)
    if headers:
        _extract_headers(headers, diag, now=now)


def extract_model_error(
    error: BaseException, *, now: float | None = None
) -> dict[str, object]:
    """Extract allowlisted upstream diagnostics from a model error chain."""
    timestamp = time() if now is None else now
    chain = _iter_exception_chain(error)
    error_type = type(error).__name__
    cause_type = next(
        (type(exc).__name__ for exc in chain[1:] if type(exc).__name__ != error_type),
        None,
    )
    diag = ModelErrorDiagnostics(error_type=error_type, cause_type=cause_type)
    for exc in chain:
        try:
            _extract_exception_fields(exc, diag, now=timestamp)
        except Exception:
            # Diagnostic extraction must never mask the upstream model exception.
            continue
    return diag.to_record()


def scrub(value):
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items() if not SECRET.search(k)}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, str):
        for name, secret in os.environ.items():
            if SECRET.search(name) and len(secret) > 5:
                value = value.replace(secret, "[redacted]")
        value = re.sub(r"(?i)bearer\s+\S+", "[redacted]", value)
    return value


TRACE_FILE = Path("/tmp/booklint-events.jsonl")


def fingerprint(message):
    return hashlib.sha256(
        json.dumps(message, sort_keys=True, ensure_ascii=False).encode()
    ).digest()


def records(path):
    """Resolve message references in stream order without interpreting tool payloads."""
    dictionary = {}
    with path.open(encoding="utf8") as stream:
        for line in stream:
            row = json.loads(line)
            if row["event"] == "message":
                if row["id"] != len(dictionary):
                    raise ValueError("Conflicting trace definition")
                dictionary[row["id"]] = row["data"]
                continue
            if "message_ids" in row:
                row["data"] = [
                    [dictionary[i] for i in group] for group in row.pop("message_ids")
                ]
            yield row


class LocalTrace(BaseCallbackHandler):
    def __init__(self):
        self.ids = None

    def restore(self):
        ids = {}
        if TRACE_FILE.exists():
            with TRACE_FILE.open("r+b") as stream:
                while line := stream.readline():
                    if not line.endswith(b"\n"):
                        stream.truncate(stream.tell() - len(line))
                        TRACE_FILE.with_suffix(".incomplete").touch()
                        break
                    row = json.loads(line)
                    if row["event"] == "message":
                        if row["id"] != len(ids):
                            raise ValueError("Invalid trace dictionary")
                        ids[fingerprint(row["data"])] = row["id"]
                    for group in row.get("message_ids", []):
                        if any(not 0 <= i < len(ids) for i in group):
                            raise ValueError("Missing definition")
        self.ids = ids

    def emit(self, event, value, meta):
        row = {
            "event": event,
            "time": time(),
            "run": str(meta["run_id"]),
            "parent": meta.get("parent_run_id"),
            "name": meta.get("name"),
            "tags": meta.get("tags", []),
        }
        if event not in ("chain.start", "chain.end"):
            row["data"] = value

        def encode(item):
            return (
                item.model_dump(mode="json")
                if hasattr(item, "model_dump")
                else str(item)
            )

        try:
            record = scrub(json.loads(json.dumps(row, default=encode)))
            with LOCK:
                if self.ids is None:
                    self.restore()
                lines = []
                pending = {}
                if event == "model.start":
                    groups = []
                    for messages in record.pop("data"):
                        group = []
                        for msg in messages:
                            h = fingerprint(msg)
                            if h not in self.ids and h not in pending:
                                pending[h] = len(self.ids) + len(pending)
                                lines.append(
                                    {"event": "message", "id": pending[h], "data": msg}
                                )
                            group.append(self.ids[h] if h in self.ids else pending[h])
                        groups.append(group)
                    record["message_ids"] = groups
                lines.append(record)
                with TRACE_FILE.open("a", encoding="utf8") as stream:
                    for item in lines:
                        print(
                            json.dumps(item, ensure_ascii=False, separators=(",", ":")),
                            file=stream,
                        )
                self.ids.update(pending)
        except (KeyError, ValueError, OSError, TypeError):
            self.ids = None
            TRACE_FILE.with_suffix(".incomplete").touch()

    def on_chat_model_start(self, serialized, messages, **kwargs):
        self.emit("model.start", messages, kwargs)

    def on_llm_end(self, response, **kwargs):
        self.emit("model.end", response, kwargs)

    def on_llm_error(self, error, **kwargs):
        self.emit("model.error", extract_model_error(error), kwargs)

    def on_tool_start(self, serialized, input_str, **kwargs):
        kwargs["name"] = kwargs.get("name") or (serialized or {}).get("name")
        self.emit("tool.start", input_str, kwargs)

    def on_tool_end(self, output, **kwargs):
        self.emit("tool.end", output, kwargs)

    def on_tool_error(self, error, **kwargs):
        self.emit("tool.error", type(error).__name__, kwargs)

    def on_chain_start(self, serialized, inputs, **kwargs):
        self.emit("chain.start", inputs, kwargs)

    def on_chain_end(self, outputs, **kwargs):
        self.emit("chain.end", outputs, kwargs)

    def on_chain_error(self, error, **kwargs):
        self.emit("chain.error", type(error).__name__, kwargs)

    def on_retry(self, retry_state, **kwargs):
        self.emit("retry", retry_state.attempt_number, kwargs)


_TRACE = LocalTrace()


def callbacks():
    return [_TRACE] if os.getenv("BOOKLINT_EVAL_CAPTURE") == "enabled" else []
