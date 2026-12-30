"""Bounded, checkpointed loop detection for one parent or child graph."""

import asyncio
import hashlib
import json

from langchain.agents.middleware import wrap_tool_call
from langchain_core.messages import ToolMessage
from pydantic import BaseModel, Field

MAX_PERIOD = 4
REPETITIONS = 3
BLOCK_LIMIT = 2
# Keep history bounded even for very long books. Only fingerprints are stored.
WINDOW = MAX_PERIOD * REPETITIONS
TRANSIENT = {"request_id", "proposal_id", "timestamp", "elapsed_ms", "duration_ms"}
ADVICE = "工具与结果连续重复。换章节或游标、读取候选上下文、复用已有子任务，或说明未完成范围后结束。"


class NoProgressError(RuntimeError):
    pass


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def outcome(name, text):
    try:
        data = json.loads(text)
    except ValueError:
        return text
    if not isinstance(data, dict):
        return data
    ignored = TRANSIENT
    if name == "delegate_task" and data.get("ok"):
        return {"ok": True}
    return {k: v for k, v in data.items() if k not in ignored}


def cycle(history, repeats=REPETITIONS):
    for size in range(1, min(MAX_PERIOD, len(history) // repeats) + 1):
        if history[-size:] * repeats == history[-size * repeats :]:
            return history[-size:]
    return []


class Guard(BaseModel):
    recent: list[str] = Field(default_factory=list)
    delegations: list[str] = Field(default_factory=list)
    blocks: int = 0
    stopped: bool = False

    revisions: dict[str, list[str]] = Field(default_factory=dict)

    def revision(self, book, version):
        # Draft versions are content-addressed manifests, independent of ticket IDs.
        history = self.revisions.setdefault(book, [])
        if history and history[-1] == version:
            return False
        history.append(version)
        del history[:-WINDOW]
        if cycle(history):
            self.stopped = True
        return bool(cycle(history, 2))

    def check(self):
        if self.stopped:
            raise NoProgressError

    def block(self, key, delegate):
        history = self.delegations if delegate else self.recent
        pattern = cycle(history)
        if not pattern or not pattern[0].startswith(key + ":"):
            return False
        history.append(pattern[0])
        del history[:-WINDOW]
        self.blocks += 1
        self.stopped = self.blocks >= BLOCK_LIMIT
        return True

    def record(self, key, result, delegate):
        pair = key + ":" + digest(result)
        self.recent.append(pair)
        del self.recent[:-WINDOW]
        if delegate:
            self.delegations.append(pair)
            del self.delegations[:-WINDOW]
        if pair not in self.recent[:-1]:
            self.blocks = 0
        return bool(cycle(self.recent) or (delegate and cycle(self.delegations)))


def signature(state, call):
    name = call["name"]
    args = call["args"].copy()
    if (
        name == "delegate_task"
        and isinstance(args.get("book_ids"), list)
        and all(isinstance(k, str) for k in args["book_ids"])
    ):
        args["book_ids"] = sorted(set(args["book_ids"]))
    versions = (
        {k: d.live.version for k, d in state.team.drafts.items()}
        if state.team
        else state.base
    )
    return digest([name, args, versions, state.context.seen])


def protection(state):
    # Serialize identical calls within a single parallel tool batch.
    from weakref import WeakValueDictionary

    locks = WeakValueDictionary()
    guard = state.context.guard

    @wrap_tool_call
    async def prevent_loop(request, handler):
        call = request.tool_call
        name = call["name"]
        key = signature(state, call)
        delegate = name == "delegate_task"
        lock = locks.setdefault(key, asyncio.Lock())
        async with lock:
            if guard.stopped or guard.block(key, delegate):
                return ToolMessage(
                    content=json.dumps(
                        dict(ok=False, error="no_progress", suggestion=ADVICE),
                        ensure_ascii=False,
                    ),
                    tool_call_id=call["id"],
                    name=name,
                    status="error",
                )
            result = await handler(request)
            data = outcome(name, result.text)
            if (
                isinstance(data, dict)
                and data.get("pending") is True
                and name in {"ask_user", "search_library"}
            ):
                return result
            warning = guard.record(key, data, delegate)
            if (
                (name == "apply_proposal" or name.startswith("edit_"))
                and isinstance(data, dict)
                and data.get("ok")
                and data.get("version")
                and data.get("book_id")
            ):
                warning = guard.revision(data["book_id"], data["version"]) or warning
            if warning:
                payload = (
                    json.loads(result.text)
                    if isinstance(data, dict)
                    else {"result": result.text}
                )
                payload["loop_warning"] = ADVICE
                return result.model_copy(
                    update={"content": json.dumps(payload, ensure_ascii=False)}
                )
            return result

    return prevent_loop
