import json
from contextlib import ExitStack
from uuid import uuid4

import httpx

from .books import digest
from .config import source


class Driver(ExitStack):
    def __init__(self, url, plan):
        super().__init__()
        self.client = self.enter_context(
            httpx.Client(base_url=url + "/api/", timeout=90, trust_env=False)
        )
        self.cfg = plan["config"]
        self.hashes = plan["hashes"]
        self.models = {k: v["id"] for k, v in plan["models"].items()}
        self.session = None
        self.books = []

    def open(self, task, mode):
        self.mode = mode
        for name in task["books"]:
            payload = source(name).read_bytes()
            if digest(payload) != self.hashes[name]:
                raise ValueError("Input changed")
            self.books.append(
                self.client.post(
                    "books",
                    headers={"Content-Type": "application/epub+zip"},
                    content=payload,
                )
                .raise_for_status()
                .json()["book_id"]
            )
        self.session = self.post("sessions", {"title": task["name"]})["id"]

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

    def events(self, after=0):
        if after >= self.cursor:
            return
        with self.client.stream(
            "GET",
            f"sessions/{self.session}/events",
            params={"after": after},
            timeout=10,
        ) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if line.startswith("data: "):
                    event = json.loads(line[6:])
                    yield event
                    if event["seq"] >= self.cursor or event["kind"] == "reset":
                        return

    def message(self, run, text, q=None, message_id=None):
        return self.post(
            f"sessions/runs/{run}/messages",
            {"message_id": message_id or str(uuid4()), "text": text, "question_id": q},
        )

    def cancel(self, run):
        return self.client.post(f"sessions/runs/{run}/cancel")

    def export(self, book):
        return self.client.get(f"books/{book}/download").raise_for_status().content
