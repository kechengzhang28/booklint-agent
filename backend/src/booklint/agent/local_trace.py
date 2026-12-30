"""Opt-in local callback for disposable evaluation workers."""

import hashlib
import json
import os
import re
from pathlib import Path
from threading import Lock
from time import time

from langchain_core.callbacks import BaseCallbackHandler

LOCK = Lock()
SECRET = re.compile(r"(?i)(?:api[_-]?key|authorization|password|secret|access_token)")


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
        self.emit("model.error", type(error).__name__, kwargs)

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
