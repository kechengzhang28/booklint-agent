import json
from contextlib import ExitStack
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright

from .config import source


class Driver(ExitStack):
    def __init__(self, url, plan):
        super().__init__()
        self.client = self.enter_context(
            httpx.Client(base_url=url + "/api/", timeout=90, trust_env=False)
        )
        self.page = None
        self.cfg = plan["config"]
        self.models = {k: v["id"] for k, v in plan["models"].items()}
        self.session = None
        self.books = []

    def open(self, task, mode):
        self.mode = mode
        paths = [source(n) for n in task["books"]]
        if self.cfg["driver"] == "api":
            for path in paths:
                self.books.append(
                    self.client.post(
                        "books",
                        headers={"Content-Type": "application/epub+zip"},
                        content=path.read_bytes(),
                    )
                    .raise_for_status()
                    .json()["book_id"]
                )
            self.session = self.post("sessions", {"title": task["scenario"]})["id"]
            return
        engine = self.enter_context(sync_playwright())
        browser = engine.chromium.launch(channel="chrome")
        self.callback(browser.close)
        page = self.page = browser.new_page()
        prefs = {
            "mode": mode,
            "main": self.models["main"],
            "child": self.models["subagent"],
            "compact": self.models["compression"],
        }
        page.add_init_script(
            "localStorage.setItem('booklint.preferences.v1', JSON.stringify("
            + json.dumps(prefs)
            + "))"
        )
        page.goto(str(self.client.base_url).removesuffix("api/"))
        self.button("添加书籍").click()
        page.get_by_text("上传 EPUB", exact=True).click()
        page.locator("input[type=file]").first.set_input_files(paths)
        expect(page.locator(".chips button")).to_have_count(len(paths), timeout=30000)

    def button(self, name):
        return self.page.get_by_role("button", name=name, exact=True).last

    def post(self, path, data):
        return self.client.post(path, json=data).raise_for_status().json()

    def send(self, text, report):
        if self.page:
            toggle = self.button("允许修复" if report else "仅检查")
            if toggle.is_visible():
                toggle.click()
            self.page.get_by_label("描述任务").fill(text)
            with self.page.expect_response(
                lambda r: r.url.endswith("/runs") and r.request.method == "POST"
            ) as event:
                self.button("发送").click()
            response = event.value
            self.session = response.url.split("/")[-2]
            return response.json()["id"]
        return self.post(
            f"sessions/{self.session}/runs",
            {
                "prompt": text,
                "mode": "report" if report else "repair",
                "book_ids": self.books,
                "autonomy": self.mode,
                "model_id": self.models["main"],
                "subagent_model_id": self.models["subagent"],
                "compression_model_id": self.models["compression"],
            },
        )["id"]

    def snapshot(self):
        data = (
            self.client.get(f"sessions/{self.session}/snapshot")
            .raise_for_status()
            .json()
        )
        self.cursor = data["cursor"]
        return data["runs"]

    def events(self):
        if not self.cursor:
            return
        with self.client.stream(
            "GET", f"sessions/{self.session}/events", timeout=10
        ) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if line.startswith("data: "):
                    event = json.loads(line[6:])
                    yield event
                    if event["seq"] >= self.cursor or event["kind"] == "reset":
                        return

    def message(self, run, text, q=None):
        if self.page:
            target = self.page.get_by_label(
                "答复" if q else "描述任务", exact=True
            ).first
            target.fill(text)
            with self.page.expect_response(
                lambda r: (
                    r.url.endswith(f"/{run}/messages") and r.request.method == "POST"
                )
            ) as response:
                self.button("答复" if q else "发送").click()
            if not response.value.ok:
                raise RuntimeError("Message rejected")
            return response.value.json()
        return self.post(
            f"sessions/runs/{run}/messages",
            {"message_id": str(uuid4()), "text": text, "question_id": q},
        )

    def cancel(self, run):
        return self.client.post(f"sessions/runs/{run}/cancel")

    def export(self, book):
        if self.page and self.button("下载 EPUB").is_visible() and len(self.books) == 1:
            with self.page.expect_download() as event:
                self.button("下载 EPUB").click()
            return event.value.path().read_bytes()
        return self.client.get(f"books/{book}/download").raise_for_status().content
