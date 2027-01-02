import json

import pytest
from booklint.agent.local_trace import scrub
from booklint.agent.models import ModelSpec, Settings
from typer.testing import CliRunner

from booklint_eval import books, config, runner
from booklint_eval.capture import changes
from booklint_eval.capture import evidence as match
from booklint_eval.cli import app
from booklint_eval.scenarios import perform


@pytest.fixture(autouse=True)
def pool(monkeypatch, tmp_path):
    spec = ModelSpec(
        id="local", provider="ollama", model="test", max_concurrency_per_tenant=1
    )
    monkeypatch.setattr(
        config, "settings", lambda: Settings(default_model="local", models=[spec])
    )
    monkeypatch.setattr(runner, "OUT", tmp_path)


@pytest.mark.parametrize(
    ("suite", "count"), [("full", 11), ("smoke", 2), ("benchmark", 14)]
)
def test_suites(suite, count):
    data = config.plan(suite)
    assert len(data["tasks"]) == count
    assert "capture" not in data["config"]
    assert data["config"]["execution"]["concurrency"] == 1
    assert all(set(t["books"]) <= data["hashes"].keys() for t in data["tasks"])


def test_benchmark_covers_all_proofreading_books_once():
    plan = config.plan("benchmark")
    expected = sorted(
        folder.name + ":input"
        for folder in (books.CASES / "synthetic").glob("*/")
        if (folder / "original.epub").is_file()
        and folder.name not in {"002-station", "003-long"}
    )
    assert len(plan["config"]["tasks"]) == 1
    assert sorted(task["books"] for task in plan["tasks"]) == [
        [code] for code in expected
    ]
    for code in expected:
        assert any(
            item.action == "repair" for item in books.answers(config.source(code))
        )


def test_epub_hash_is_platform_independent(tmp_path, monkeypatch):
    import runpy
    import sys
    from zipfile import ZipFile

    write = runpy.run_path(str(books.CASES / "synthetic/build_shorts.py"))["write"]
    fixture = config.source("004-warehouse")
    with ZipFile(fixture) as archive:
        files = {name: archive.read(name).decode() for name in archive.namelist()}
    for platform in ("win32", "linux"):
        with monkeypatch.context() as patch:
            patch.setattr(sys, "platform", platform)
            write(tmp_path / platform, files)
    published = fixture.read_bytes()
    assert (tmp_path / "win32").read_bytes() == published
    assert (tmp_path / "linux").read_bytes() == published


def test_synthetic_answer_keys():
    for original in (books.CASES / "synthetic").glob("*/original.epub"):
        assert books.metadata(original.parent)
        for source in original.parent.rglob("*.epub"):
            items = books.answers(source)
            if not items:
                assert (
                    original.parent.name in {"002-station", "003-long"}
                    and source == original
                )
                continue
            for path, status in [(source, "unchanged"), (original, "restored")]:
                results = match(source, path.read_bytes(), items)
                assert len(results) == len(items)
                for result in results:
                    expected = status if result["action"] == "repair" else "preserved"
                    assert result["status"] == expected, (
                        source,
                        result["id"],
                        result["original"],
                    )


def test_protected_text_and_report_are_separate(tmp_path):
    from zipfile import ZipFile

    path = config.source("005-motives")
    items = books.answers(path)
    report = next(i for i in items if i.action == "report")
    output = tmp_path / "output.epub"
    with ZipFile(path) as before, ZipFile(output, "w") as after:
        for name in before.namelist():
            data = before.read(name)
            if name == report.path:
                data = data.replace(report.original.encode(), b"X")
            after.writestr(name, data)
    result = match(path, output.read_bytes(), [report], report.original)[0]
    assert result["status"] == "changed"
    assert result["report_review"] == report.original
    assert result["summary_match"] is True
    assert "005-motives" in runner.snapshots({"hashes": {"005-motives": None}})

    removed = tmp_path / "removed.epub"
    with ZipFile(path) as before, ZipFile(removed, "w") as after:
        for name in before.namelist():
            if name != report.path:
                after.writestr(name, before.read(name))
    assert match(path, removed.read_bytes(), [report])[0]["status"] == "changed"


def test_cli(monkeypatch):
    results = []
    monkeypatch.setattr(runner, "launch", results.append)
    result = CliRunner().invoke(app, ["run", "smoke"])
    assert result.exit_code == 0, result.output
    assert len(results[0]["tasks"]) == 2


def test_filter_and_capture(tmp_path):
    record = {
        "language": "zh",
        "characters": 123,
        "split": "dev",
        "tags": ["a", "b"],
    }
    assert books.matches(
        record, {"language": "zh", "min_characters": 122, "tags": ["b"]}
    )
    assert not books.matches(record, {"tags": ["c"]})
    assert scrub({"authorization": "never", "events": [{"api_key": "unknown"}]}) == {
        "events": [{}]
    }


def evidence(path, data):
    return match(path, data, books.answers(path))


def test_prepared_answers():
    path = config.source("002-station:input")
    clean = config.source("002-station").read_bytes()
    data = path.read_bytes()
    assert len(changes(data, clean)) == 2
    assert len(evidence(path, data)) == 2
    assert {e["status"] for e in evidence(path, data)} == {"unchanged"}
    assert {e["status"] for e in evidence(path, clean)} == {"restored"}


def make_plan(tmp_path, code):
    path = tmp_path / "test.yaml"

    path.write_text(
        f"name: test\ntasks:\n - name: test\n   books: ['{code}']\n   messages: [check]\n"
    )
    return config.plan(str(path))


def test_resume(tmp_path):
    class Completed:
        def snapshot(self):
            return [
                {"id": rid, "status": "completed", "book_ids": ["b"]}
                for rid in ("first", "second")
            ]

    row = {"session": "s", "book_ids": ["b"]}
    job = config.plan("full")["tasks"][6]
    assert perform(Completed(), job, tmp_path, row, 0, tmp_path / "stop") == "completed"
    assert row["run"] == "second"


def test_changed_paragraphs():
    from booklint_eval.capture import losses

    original = config.source("002-station").read_bytes()
    damaged = config.source("002-station:input").read_bytes()
    delta = changes(original, damaged)
    assert any(
        row["path"].endswith("chapter-1.xhtml")
        for row in losses(original, damaged, delta)
    )


def test_read_prepared_variant(tmp_path, monkeypatch):
    data = config.source("002-station:input").read_bytes()
    folder = tmp_path / "real" / "002-station"
    folder.mkdir(parents=True)
    (folder / "original.epub").write_bytes(data)
    monkeypatch.setattr(books, "CASES", tmp_path)
    path = folder / "samples/demo/input.epub"
    path.parent.mkdir(parents=True)
    assert config.source("002-station:demo") == path
    path.write_bytes(data)
    plan = make_plan(tmp_path, "002-station:demo")
    assert plan["hashes"]["002-station:demo"] == books.digest(data)
    assert set(plan["models"]) == {"main", "subagent", "compression"}
    assert path.read_bytes() == data


@pytest.mark.parametrize("command", ["books", "generate"])
def test_no_dataset_authoring_commands(command):
    assert CliRunner().invoke(app, [command, "--help"]).exit_code == 2


def test_partial_capture(tmp_path):
    from types import SimpleNamespace

    import httpx

    from booklint_eval.capture import capture_usage

    def respond(request):
        assert request.url.params["session_id"] == "session"
        return httpx.Response(
            200,
            json=[
                {
                    "usage": {
                        "input_tokens": None,
                        "output_tokens": None,
                        "known_input_tokens": 12,
                        "known_output_tokens": 5,
                    },
                    "model_calls": [{"role": "main"}],
                }
            ],
        )

    state = {"status": "timeout"}
    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="http://test"
    ) as client:
        driver = SimpleNamespace(client=client, session="session")
        capture_usage(driver, tmp_path, state)
        capture_usage(driver, tmp_path, state)
    totals = runner.totals(state)
    assert totals == {"tokens": None, "known_tokens": 17}
    assert json.loads((tmp_path / "model_calls.jsonl").read_text()) == {"role": "main"}


def test_metadata_is_optional_and_read_only(tmp_path):
    assert not books.matches(books.metadata(tmp_path), {"tags": ["footnotes"]})
    path = tmp_path / "metadata.yaml"
    assert not path.exists()
    path.write_text("split: dev\ntags: [footnotes]")
    assert books.matches(books.metadata(tmp_path), {"tags": ["footnotes"]})
    assert path.read_text() == "split: dev\ntags: [footnotes]"


def test_split_and_missing_fields():
    assert not books.matches({"tags": ["a"]}, {"tags": ["a"]})
    assert not books.matches({"split": "holdout"}, {})
    assert books.matches({"split": "holdout"}, {"split": "holdout"})
    assert not books.matches({"split": "dev"}, {"min_characters": 0})


def test_descriptive_answer_and_validation(tmp_path, monkeypatch):
    data = config.source("002-station:input").read_bytes()
    monkeypatch.setattr(books, "CASES", tmp_path)
    folder = tmp_path / "real/book"
    sample = folder / "samples/typo"
    sample.mkdir(parents=True)
    (folder / "original.epub").write_bytes(data)
    path = sample / "input.epub"
    path.write_bytes(data)
    answer = sample / "errors.json"
    entry = {"id": "E001", "type": "consistency", "description": "Check chapters"}
    books.save(answer, {"errors": [entry]})
    assert evidence(path, data) == [dict(entry, status="unknown", summary_match=None)]
    assert make_plan(tmp_path, "book:typo")["hashes"]
    for invalid in [
        [entry, entry],
        [dict(entry, confirmed=True)],
        [{"type": "typo"}],
        [dict(entry, action="keep")],
        [
            dict(
                entry,
                action="report",
                path="a.xhtml",
                original="x",
                expected=["y"],
            )
        ],
        [dict(entry, action="repair", path="a.xhtml", original="x")],
        [dict(entry, action="repair", path="a.xhtml", original="x", expected=[])],
    ]:
        books.save(answer, {"errors": invalid})
        with pytest.raises(ValueError):
            make_plan(tmp_path, "book:typo")


def test_ambiguous_and_alternative(tmp_path):
    from zipfile import ZipFile

    path = tmp_path / "input.epub"
    entry = {
        "id": "E1",
        "type": "typo",
        "description": "fix",
        "path": "a.xhtml",
        "original": "bad",
        "expected": ["good", "fine"],
    }
    books.save(tmp_path / "errors.json", {"errors": [entry]})

    def epub(name, text):
        file = tmp_path / name
        with ZipFile(file, "w") as archive:
            archive.writestr("mimetype", "application/epub+zip")
            archive.writestr("a.xhtml", text)
        return file.read_bytes()

    context = "abcdefgh bad ijklmnop"
    fixed = context.replace("bad", "good")
    epub("input.epub", "first " + context + " last")
    assert (
        evidence(path, epub("output.epub", "other " + fixed + " end"))[0]["status"]
        == "restored"
    )
    assert (
        evidence(path, epub("output.epub", "other " + fixed * 2))[0]["status"]
        == "unknown"
    )
    epub("input.epub", "first " + context + " plus " + fixed)
    assert (
        evidence(path, epub("output.epub", "other " + fixed))[0]["status"] == "unknown"
    )

    epub("input.epub", "a bad word")
    after = epub("output.epub", "a fine word")
    assert evidence(path, after)[0]["status"] == "accepted"
    epub("input.epub", "a bad word and bad")
    assert evidence(path, after)[0]["status"] == "unknown"

    epub("input.epub", "bad")
    assert evidence(path, epub("output.epub", "badger"))[0]["status"] == "unknown"


def test_catalog_only_reads_book_collections(tmp_path, monkeypatch):
    assert config.source("001-lighthouse:input").is_file()
    monkeypatch.setattr(books, "CASES", tmp_path)
    for folder in [
        tmp_path / "ignored",
        tmp_path / "synthetic/demo",
        tmp_path / "real/private",
    ]:
        folder.mkdir(parents=True)
        (folder / "original.epub").touch()
    assert set(books.catalog()) == {"demo", "private"}
    (tmp_path / "real/demo").mkdir()
    (tmp_path / "real/demo/original.epub").touch()
    with pytest.raises(ValueError, match="Duplicate book ID"):
        books.catalog()


def test_api_only(tmp_path):
    plan = config.plan("smoke")
    assert "driver" not in plan["config"]
    runner.verify(plan)
    path = tmp_path / "browser.yaml"
    path.write_text("scenario: A1\nbooks: [002-station]\ndriver: browser\n")
    with pytest.raises(ValueError, match="driver"):
        config.plan(str(path))


def test_api_workflow(monkeypatch):
    import httpx

    from booklint_eval.drivers import Driver

    plan = config.plan("smoke")
    calls = []

    def handle(request):
        path = request.url.path
        calls.append((request.method, path))
        if path == "/api/books":
            assert request.content == config.source("002-station").read_bytes()
            return httpx.Response(201, json={"book_id": "book"})
        if path == "/api/sessions":
            return httpx.Response(201, json={"id": "session"})
        if path == "/api/sessions/session/runs":
            body = json.loads(request.content)
            assert body["book_ids"] == ["book"]
            assert body["mode"] == "report"
            return httpx.Response(201, json={"id": "run"})
        if path == "/api/sessions/runs/run/messages":
            assert json.loads(request.content)["question_id"] == "question"
            return httpx.Response(200, json={"ok": True})
        assert path == "/api/books/book/download"
        return httpx.Response(200, content=b"export")

    client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(handle), **kw),
    )
    with Driver("http://test", plan) as driver:
        driver.open(plan["tasks"][0], "standard")
        run = driver.send("check", True)
        assert driver.message(run, "yes", "question")["ok"]
        assert driver.export("book") == b"export"
    assert [method for method, _ in calls] == ["POST"] * 4 + ["GET"]


@pytest.mark.parametrize("interaction", ["multi_turn", "steer"])
def test_followups(tmp_path, monkeypatch, interaction):
    from booklint_eval import scenarios

    monkeypatch.setattr(scenarios.time, "sleep", lambda _: None)
    job = next(
        t for t in config.plan("full")["tasks"] if t["interaction"] == interaction
    )
    sent = []

    class Stub:
        count = 0

        def open(self, job, mode):
            self.session = "s"
            self.books = ["b"]

        def send(self, msg, report):
            sent.append(msg)
            return "r"

        def snapshot(self):
            self.count += 1
            return [
                {
                    "id": "r",
                    "status": "running" if self.count == 1 else "completed",
                    "questions": [],
                }
            ]

        cursor = 2

        def events(self, after):
            yield {"kind": "tool_start", "seq": 1, "run_id": "other"}
            yield {"kind": "tool_start", "seq": 2, "run_id": "r"}

        def message(self, rid, msg, message_id):
            sent.append(msg)

    state = {}
    assert (
        perform(Stub(), job, tmp_path, state, float("inf"), tmp_path / "stop")
        == "completed"
    )
    assert sent == job["messages"]
    if interaction == "steer":
        assert state["steers"][0]["seq"] == 2


def test_replay_and_frozen_answers(tmp_path, monkeypatch):
    data = config.plan("full")
    folder = runner.allocate("test")
    assert runner.allocate("test") != folder
    runner.freeze(data, folder, runner.snapshots(data))
    books.save(folder / "manifest.json", data)
    books.save(folder / "state.json", {"status": "finished"})
    statuses = ["failed", "timeout", "interrupted", "cancelled"] + ["completed"] * 7
    (folder / "results.jsonl").write_text(
        "".join(
            json.dumps({"index": i, "status": v}) + "\n" for i, v in enumerate(statuses)
        )
    )
    results = []
    monkeypatch.setattr(runner, "launch", results.append)
    runner.rerun(folder.name, failed=True)
    selected = results[0]
    assert selected["original_indices"] == [0, 1, 2]
    assert list(runner.snapshots(selected, folder)) == ["002-station:input"]
    (folder / data["answers"]["002-station:input"]["path"]).write_text("{}")
    with pytest.raises(ValueError, match="snapshot"):
        runner.snapshots(selected, folder)


@pytest.mark.parametrize(
    "invalid",
    [
        {"messages": []},
        {"interaction": "steer"},
        {"user": {"strategy": "custom"}},
        {"user": {"strategy": "persona"}},
        {"mode": "bogus"},
        {"books": []},
        {"grouping": "batch"},
    ],
)
def test_invalid_tasks(tmp_path, invalid):
    cfg = config.plan("smoke")["config"]
    cfg["tasks"][0].update(invalid)
    path = tmp_path / "case.yaml"
    path.write_text(json.dumps(cfg))
    with pytest.raises(ValueError):
        config.plan(str(path))


def test_stop_before_dispatch():
    from booklint_eval.queue import dispatch

    seen = []
    dispatch([1, 2], 2, seen.append, lambda: True)
    assert not seen


def test_isolated_artifacts(tmp_path):
    import httpx

    from booklint_eval.capture import collect

    data = config.plan("smoke")
    runner.freeze(data, tmp_path, runner.snapshots(data))

    class Stub:
        session = "s"
        hashes = data["hashes"]
        client = httpx.Client(
            base_url="http://test",
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[])),
        )

        def snapshot(self):
            return [{"mode": "repair", "status": "completed", "autonomy": "standard"}]

        cursor = 0

        def events(self, after):
            return []

        def export(self, bid):
            return config.source("002-station").read_bytes()

    for task in data["tasks"]:
        folder = tmp_path / task["name"]
        folder.mkdir()
        collect(Stub(), folder, task, {"book_ids": ["b"]}, tmp_path, data["answers"])
        assert bool(list(folder.rglob("output.epub"))) == (task["name"] == "repair")
        runner.consolidate(folder)
        assert (
            json.loads((folder / "events.jsonl").read_text())["kind"]
            == "conversation_snapshot"
        )


def test_archive_beyond_replay_window(tmp_path):
    from booklint_eval.capture import archive_events, restore_cursor

    class Stream:
        def events(self, after):
            assert self.cursor - after <= 512
            for seq in range(after + 1, self.cursor + 1):
                yield {"seq": seq, "kind": "tool_start"}

    stream = Stream()
    state = {}
    for stream.cursor in range(1, 1200, 61):
        archive_events(stream, tmp_path, state)
    state = {}
    restore_cursor(tmp_path, state)
    stream.cursor = 1277
    archive_events(stream, tmp_path, state, final=True)
    assert "missing_events" not in state
    lines = (tmp_path / "events.jsonl").read_bytes().splitlines()
    assert [json.loads(line)["seq"] for line in lines] == list(range(1, 1278))


@pytest.mark.parametrize("failure", [None, "disconnect", "unavailable"])
def test_export_validation_disconnect(failure):
    import httpx

    from booklint_eval.capture import validate_export

    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.path == "/api/epub/validate"
        assert request.content == b"book"
        if len(requests) == 1 or failure == "disconnect":
            raise httpx.ReadError("closed")
        return httpx.Response(503 if failure else 200, json={"valid": True})

    with httpx.Client(
        base_url="http://test/api/", transport=httpx.MockTransport(handler)
    ) as client:
        result = validate_export(client, b"book")
    assert len(requests) == 2
    assert (
        result
        == {
            None: {"valid": True},
            "disconnect": {"error": "ReadError"},
            "unavailable": {"error": 503},
        }[failure]
    )
