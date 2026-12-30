import json
from contextlib import ExitStack
from uuid import uuid4

import httpx

from .config import source


class Driver(ExitStack):
    def __init__(self, url, plan):
        super().__init__()
        self.client = self.enter_context(
            httpx.Client(base_url=url + "/api/", timeout=90, trust_env=False)
        )
        self.cfg = plan["config"]
        self.models = {k: v["id"] for k, v in plan["models"].items()}
        self.session = None
        self.books = []

    def open(self, task, mode):
        self.mode = mode
        for name in task["books"]:
            self.books.append(
                self.client.post(
                    "books",
                    headers={"Content-Type": "application/epub+zip"},
                    content=source(name).read_bytes(),
                )
                .raise_for_status()
                .json()["book_id"]
            )
        self.session = self.post("sessions", {"title": task["scenario"]})["id"]

    def post(self, path, data):
        return self.client.post(path, json=data).raise_for_status().json()

    def send(self, text, report):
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
        return self.post(
            f"sessions/runs/{run}/messages",
            {"message_id": str(uuid4()), "text": text, "question_id": q},
        )

    def cancel(self, run):
        return self.client.post(f"sessions/runs/{run}/cancel")

    def export(self, book):
        return self.client.get(f"books/{book}/download").raise_for_status().content
