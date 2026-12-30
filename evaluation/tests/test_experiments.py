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
    for module in (config,):
        monkeypatch.setattr(
            module, "settings", lambda: Settings(default_model="local", models=[spec])
        )
    for module in (runner,):
        monkeypatch.setattr(module, "OUT", tmp_path)


@pytest.mark.parametrize(("suite", "count"), [("full", 11), ("smoke", 2)])
def test_suites(suite, count):
    data = config.plan(suite)
    assert len(data["tasks"]) == count
    assert "capture" not in data["config"]
    assert data["config"]["execution"]["concurrency"] == 1
    assert all(set(t["books"]) <= data["hashes"].keys() for t in data["tasks"])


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
    path = config.source("station:input")
    clean = config.source("station").read_bytes()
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

    original = config.source("station").read_bytes()
    damaged = config.source("station:input").read_bytes()
    delta = changes(original, damaged)
    assert any(
        row["path"].endswith("chapter-1.xhtml")
        for row in losses(original, damaged, delta)
    )


def test_read_prepared_variant(tmp_path, monkeypatch):
    data = config.source("station:input").read_bytes()
    folder = tmp_path / "real" / "station"
    folder.mkdir(parents=True)
    (folder / "original.epub").write_bytes(data)
    monkeypatch.setattr(books, "CASES", tmp_path)
    path = folder / "samples/demo/input.epub"
    path.parent.mkdir(parents=True)
    assert config.source("station:demo") == path
    path.write_bytes(data)
    plan = make_plan(tmp_path, "station:demo")
    assert plan["hashes"]["station:demo"] == books.digest(data)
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
    data = config.source("station:input").read_bytes()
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
    for invalid in [[entry, entry], [dict(entry, confirmed=True)], [{"type": "typo"}]]:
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
    path.write_text("scenario: A1\nbooks: [station]\ndriver: browser\n")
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
            assert request.content == config.source("station").read_bytes()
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
