"""Opt-in local Chrome acceptance with the product graph and a scripted model."""

import asyncio
import json
import re
import socket
import threading
import time
from contextlib import asynccontextmanager
from zipfile import ZipFile

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import AIMessage
from live_browser import main
from playwright.sync_api import expect, sync_playwright
from test_interaction import answer, done, tool
from test_multi import second
from test_review import Script, edit
from test_scheduler import job as job

from booklint.app import static
from booklint.library import current_tenant, router, workspace
from booklint.sessions import router as sessions
from booklint.shelf import router as shelf


def test_local_ui(job, monkeypatch):
    scheduler, first = job

    def respond(self, messages, *args, **kwargs):
        last = messages[-1]
        if last.type == "human":
            return answer(tool("check"))
        result = json.loads(last.content)
        if last.name == "check":
            if "任务模式：report" in messages[0].text:
                return answer(done())
            return answer(
                tool(
                    "edit_source",
                    expected_version=result["result"]["version"],
                    changes=[
                        dict(
                            path="EPUB/nav.xhtml",
                            line=1,
                            original="lost.xhtml",
                            replacement="chapter-2.xhtml",
                        )
                    ],
                )
            )
        return answer(AIMessage(content="## 已修订"))

    monkeypatch.setattr(Script, "_generate", respond)

    @asynccontextmanager
    async def lifespan(app):
        app.state.scheduler = scheduler
        task = asyncio.create_task(scheduler.serve())
        try:
            yield
        finally:
            scheduler.stopping = True
            scheduler.wake.set()
            await task

    app = FastAPI(lifespan=lifespan)
    for routes in (router, sessions, shelf):
        app.include_router(routes)
    app.dependency_overrides[workspace] = lambda: scheduler.space
    app.dependency_overrides[current_tenant] = lambda: scheduler.store.tenant
    app.mount("/", StaticFiles(directory=static, html=True))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        monkeypatch.setenv("BOOKLINT_E2E_PORT", str(sock.getsockname()[1]))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        worker.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            main()
            interaction(scheduler, first, sock.getsockname()[1], monkeypatch)
        finally:
            server.should_exit = True
            worker.join(timeout=10)


def interaction(scheduler, first, port, monkeypatch):
    store = scheduler.store
    ids = [first.book_id, second(scheduler).book_id]
    validate = scheduler.space.validate_publication

    release = threading.Event()

    def validate_one(tenant, base, content):
        assert release.wait(45)
        if base.record.book_id == ids[1]:
            raise ValueError("invalid revision")
        return validate(tenant, base, content)

    monkeypatch.setattr(scheduler.space, "validate_publication", validate_one)
    session = store.create("等待用户")
    batch = store.create("部分交付")
    actions = iter(
        [
            tool("ask_user", question="是否保留书名？", options=["保留"]),
            AIMessage(content="## 已修订"),
            tool("check", book_id=ids[0]),
            tool("check", book_id=ids[1]),
            tool("edit_text", book_id=ids[0], **edit(first.current_version)),
            tool(
                "edit_text",
                book_id=ids[1],
                **edit(scheduler.space.load_book(store.tenant, ids[1]).version),
            ),
        ]
    )

    def respond(self, messages, *args, **kwargs):
        action = next(actions, None)
        if action:
            return answer(action)
        return answer(done())

    monkeypatch.setattr(Script, "_generate", respond)
    store.submit(session, [first.book_id], "请先确认", "report", "script")
    with sync_playwright() as engine:
        browser = engine.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page()
        page.set_default_timeout(15000)
        page.goto(f"http://127.0.0.1:{port}")
        nav = page.locator("nav")
        nav.get_by_text("等待用户", exact=True).click()
        page.get_by_text("是否保留书名？", exact=True).wait_for()
        page.get_by_label("描述任务").fill("只处理正文")
        page.get_by_role("button", name="发送", exact=True).click()
        page.get_by_text("待读取 · 只处理正文", exact=True).wait_for()
        page.get_by_role("button", name=re.compile(r"^保\s*留$")).click()
        page.get_by_role("button", name=re.compile(r"^答\s*复$")).click()
        page.locator(".agent-turn").get_by_text("已完成", exact=True).first.wait_for()
        store.submit(batch, ids, "校对两本书", "repair", "script")
        nav.get_by_text("部分交付", exact=True).click()
        try:
            page.get_by_text("发布中", exact=True).wait_for()
            expect(page.locator(".agent-compose .ant-select-disabled")).to_contain_text(
                "完成后发送"
            )
            page.get_by_label("描述任务").fill("排队复核")
            page.get_by_role("button", name="发送", exact=True).click()
            expect(page.locator(".agent-compose")).to_contain_text("排队 · 排队复核")
            assert store.history(batch)[1]["status"] == "queued"
            expect(page.get_by_text("立即引导", exact=True)).to_have_count(0)
            page.get_by_role("button", name=re.compile(r"^撤\s*回$")).click()
            expect(page.locator(".agent-compose")).not_to_contain_text("排队复核")
        finally:
            release.set()
        page.locator(".agent-turn").get_by_text(
            "处理失败", exact=False
        ).first.wait_for()
        expect(page.get_by_role("button", name="下载 EPUB", exact=True)).to_have_count(
            1
        )
        with page.expect_download() as download:
            page.get_by_role("button", name="下载交付包（1）").click()
        with ZipFile(download.value.path()) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert [item["book_id"] for item in manifest["files"]] == ids[:1]
            assert [item["book_id"] for item in manifest["omitted"]] == ids[1:]
        nav.get_by_text("等待用户", exact=True).click()
        expect(page.locator(".agent-turn")).to_have_count(1)
        expect(page.locator(".agent-markdown h2")).to_have_text("已修订")
        expect(page.locator(".agent-turn")).to_contain_text("已读取 · 只处理正文")
        monkeypatch.setattr(
            Script,
            "_generate",
            lambda *args, **kwargs: answer(tool("ask_user", question="要继续吗？")),
        )
        page.get_by_label("描述任务").fill("准备取消")
        page.get_by_role("button", name="发送", exact=True).click()
        page.get_by_text("要继续吗？", exact=True).wait_for()
        page.get_by_role("button", name="取消任务").click()
        expect(page.locator(".agent-turn").nth(1)).to_contain_text("已取消")
        browser.close()
