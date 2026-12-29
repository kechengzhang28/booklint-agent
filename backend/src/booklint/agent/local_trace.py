"""Opt-in local callback for disposable evaluation workers."""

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


class LocalTrace(BaseCallbackHandler):
    def __init__(self, level):
        self.level = level

    def emit(self, event, value, meta):
        row = dict(
            event=event,
            time=time(),
            run=str(meta["run_id"]),
            parent=meta.get("parent_run_id"),
            name=meta.get("name"),
        )
        if event == "model.end" and getattr(value, "generations", None):
            row["usage"] = [
                getattr(getattr(gen, "message", None), "usage_metadata", None)
                for group in value.generations
                for gen in group
            ]
        if self.level == "full" or event.startswith("tool") or event == "retry":
            row["data"] = value

        def encode(item):
            return (
                item.model_dump(mode="json")
                if hasattr(item, "model_dump")
                else str(item)
            )

        try:
            record = scrub(json.loads(json.dumps(row, default=encode)))
            with (
                LOCK,
                TRACE_FILE.open("a", encoding="utf8") as stream,
            ):
                print(json.dumps(record, ensure_ascii=False), file=stream)
        except (ValueError, OSError, TypeError):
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


def callbacks():
    level = os.getenv("BOOKLINT_EVAL_CAPTURE")
    return [LocalTrace(level)] if level in ("standard", "full") else []
