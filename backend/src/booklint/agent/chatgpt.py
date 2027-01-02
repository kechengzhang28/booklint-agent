"""ChatGPT plan usage via the public streaming Responses API."""

import asyncio
import hashlib
import json
import os
import uuid

import httpx
from langchain_openai import ChatOpenAI

from .chatgpt_auth import API, PlanError, Session
from .local_trace import LocalTrace


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    ).digest()


class Prefix:
    """Compare serialized input items without retaining text or emitting hashes."""

    def __init__(self):
        self.run = uuid.uuid4().hex
        self.items = []
        self.options = None
        self.index = 0
        self.trace = LocalTrace()

    def compare(self, body):
        opts = digest({k: v for k, v in body.items() if k != "input"})
        items = [digest(v) for v in body["input"]]
        common = 0
        for old, new in zip(self.items, items, strict=False):
            if old != new:
                break
            common += 1
        self.index += 1
        result = dict(
            request=self.index,
            previous=len(self.items),
            common=common,
            current=len(items),
            options_unchanged=self.options == opts if self.options else None,
        )
        self.items, self.options = items, opts
        return result


def adapt(req, token, prefix):
    if str(req.url) != API + "/responses" or req.method != "POST":
        raise PlanError("不可用的 ChatGPT 端点")
    body = json.loads(req.content)
    if not body.get("stream") or body.get("store") is not False:
        raise PlanError("ChatGPT 订阅要求无状态流式请求")
    for item in body["input"]:
        if item.get("role") == "system":
            item["role"] = "developer"
        if item.get("type") == "function_call":
            item["namespace"] = "booklint"
    if body.get("tools"):
        body["tools"] = [
            dict(
                type="namespace",
                name="booklint",
                description="BookLint EPUB tools",
                tools=body["tools"],
            )
        ]
    if os.getenv("BOOKLINT_EVAL_CAPTURE") == "enabled":
        prefix.trace.emit("model.prefix", prefix.compare(body), {"run_id": prefix.run})
    headers = req.headers.copy()
    headers.pop("content-length", None)
    headers["authorization"] = "Bearer " + token
    return httpx.Request(
        req.method, req.url, headers=headers, json=body, extensions=req.extensions
    )


class Wire(httpx.AsyncHTTPTransport):
    def __init__(self, session):
        super().__init__()
        self.session = session
        self.prefix = Prefix()

    async def handle_async_request(self, request):
        token = await asyncio.to_thread(self.session.token)
        return await super().handle_async_request(adapt(request, token, self.prefix))


class SyncWire(httpx.HTTPTransport):
    def __init__(self, session):
        super().__init__()
        self.session = session
        self.prefix = Prefix()

    def handle_request(self, request):
        return super().handle_request(adapt(request, self.session.token(), self.prefix))


def create(spec):
    session = Session()
    timeout = spec.request_timeout_seconds
    return ChatOpenAI(
        model=spec.model,
        reasoning={"effort": spec.reasoning_effort or "medium"},
        api_key="local-plan-placeholder",
        base_url=API,
        use_responses_api=True,
        streaming=True,
        store=False,
        stream_usage=False,
        max_retries=0,
        http_client=httpx.Client(transport=SyncWire(session), timeout=timeout),
        http_async_client=httpx.AsyncClient(transport=Wire(session), timeout=timeout),
    )
