"""Unit tests for Docker Compose image reuse helpers in toolchain_e2e."""

import io
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import toolchain_e2e


def record_subprocess(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        stdout = "127.0.0.1:18080\n" if "port" in cmd else ""
        return SimpleNamespace(stdout=stdout)

    monkeypatch.setattr(toolchain_e2e.subprocess, "run", fake_run)
    return calls


def compose_files(cmd: list[str]) -> list[str]:
    return [cmd[idx + 1] for idx, token in enumerate(cmd) if token == "-f"]


def test_default_local_mode_builds_and_removes_local_images(
    monkeypatch, tmp_path_factory
):
    monkeypatch.delenv(toolchain_e2e.E2E_IMAGE_ENV, raising=False)
    calls = record_subprocess(monkeypatch)

    with toolchain_e2e.isolated_stack(tmp_path_factory) as compose:
        toolchain_e2e.ensure_images(compose)
        stack = toolchain_e2e.start_stack(compose)
        assert stack.address == "http://127.0.0.1:18080/api/books"

    assert all(cmd[:3] != ["docker", "image", "inspect"] for cmd in calls)
    for cmd in calls:
        assert compose_files(cmd) == [str(toolchain_e2e.ROOT / "compose.yaml")]

    assert calls[0][-3:] == ["build", "app", "migrate"]
    assert calls[1][-6:] == ["up", "--build", "-d", "--wait", "--wait-timeout", "120"]
    assert calls[2][-3:] == ["port", "app", "8000"]
    assert calls[3][-4:] == ["down", "--volumes", "--rmi", "local"]


def test_prebuilt_image_mode_reuses_image_and_skips_rmi(monkeypatch, tmp_path_factory):
    image = "booklint-ci:e2e"
    monkeypatch.setenv(toolchain_e2e.E2E_IMAGE_ENV, image)
    calls = record_subprocess(monkeypatch)

    with toolchain_e2e.isolated_stack(tmp_path_factory) as compose:
        toolchain_e2e.ensure_images(compose)
        toolchain_e2e.start_stack(compose)

    assert calls[0] == ["docker", "image", "inspect", image]
    compose_calls = calls[1:]
    assert len(compose_calls) == 3

    files = compose_files(compose_calls[0])
    assert len(files) == 2
    assert files[0] == str(toolchain_e2e.ROOT / "compose.yaml")
    override = Path(files[1])
    assert override.name == "image.override.yaml"
    assert override.read_text(encoding="utf8") == (
        'services:\n  migrate:\n    image: "booklint-ci:e2e"\n'
        '  app:\n    image: "booklint-ci:e2e"\n'
    )

    for cmd in compose_calls:
        assert compose_files(cmd) == files

    assert compose_calls[0][-6:] == [
        "up",
        "--no-build",
        "-d",
        "--wait",
        "--wait-timeout",
        "120",
    ]
    assert compose_calls[1][-3:] == ["port", "app", "8000"]
    assert compose_calls[2][-2:] == ["down", "--volumes"]
    assert "--rmi" not in compose_calls[2]


def test_prebuilt_image_mode_keeps_override_for_external_stack(
    monkeypatch, tmp_path_factory
):
    image = "booklint-ci:e2e"
    monkeypatch.setenv(toolchain_e2e.E2E_IMAGE_ENV, image)
    calls = record_subprocess(monkeypatch)

    with toolchain_e2e.isolated_stack(tmp_path_factory, external=True) as compose:
        toolchain_e2e.start_stack(compose)

    assert calls[0] == ["docker", "image", "inspect", image]
    compose_calls = calls[1:]
    override_path = compose_files(compose_calls[0])[1]

    assert compose_files(compose_calls[0]) == [
        str(toolchain_e2e.ROOT / "compose.yaml"),
        override_path,
    ]
    assert compose_files(compose_calls[1]) == [
        str(toolchain_e2e.ROOT / "compose.yaml"),
        override_path,
    ]
    assert compose_files(compose_calls[2]) == [
        str(toolchain_e2e.ROOT / "compose.external.yaml"),
        override_path,
    ]
    assert compose_calls[2][-6:] == [
        "up",
        "--no-build",
        "-d",
        "--wait",
        "--wait-timeout",
        "120",
    ]
    assert compose_files(compose_calls[4]) == [
        str(toolchain_e2e.ROOT / "compose.yaml"),
        override_path,
    ]
    assert compose_calls[4][-2:] == ["down", "--volumes"]
    assert "--rmi" not in compose_calls[4]


class FakeWorkerProcess:
    def __init__(
        self, responses: list[toolchain_e2e.WorkerResponse], events: list[str]
    ):
        self.events = events
        self.written: list[str] = []
        self._responses = [json.dumps(item) + "\n" for item in responses]
        self._closed = False
        self.stdin = _RecordingStdin(self.written, self._on_close)
        self.stdout = io.StringIO("".join(self._responses))
        self.stderr = io.StringIO("")

    def _on_close(self) -> None:
        self._closed = True
        self.events.append("worker_close")

    def poll(self):
        return 0 if self._closed else None

    def wait(self, timeout=None):
        self.events.append("worker_wait")
        return 0

    def terminate(self):
        self._closed = True
        self.events.append("worker_terminate")


class _RecordingStdin:
    def __init__(self, sink: list[str], on_close):
        self._sink = sink
        self._on_close = on_close

    def write(self, data: str) -> int:
        self._sink.append(data)
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self._on_close()


def test_persistent_worker_reused_and_closed_before_stop_and_down(
    monkeypatch, tmp_path_factory
):
    monkeypatch.delenv(toolchain_e2e.E2E_IMAGE_ENV, raising=False)
    events: list[str] = []
    procs: list[FakeWorkerProcess] = []
    popen_cmds: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        events.append("run:" + " ".join(cmd[-2:]))
        stdout = "127.0.0.1:18080\n" if "port" in cmd else ""
        return SimpleNamespace(stdout=stdout)

    def fake_popen(cmd, **_kwargs):
        popen_cmds.append(list(cmd))
        events.append("worker_start")
        responses = (
            [{"result": {"ok": 1}}, {"result": {"ok": 2}}]
            if len(procs) == 0
            else [{"result": {"ok": 3}}]
        )
        proc = FakeWorkerProcess(responses, events)
        procs.append(proc)
        return proc

    monkeypatch.setattr(toolchain_e2e.subprocess, "run", fake_run)
    monkeypatch.setattr(toolchain_e2e.subprocess, "Popen", fake_popen)

    with toolchain_e2e.isolated_stack(tmp_path_factory) as compose:
        stack = toolchain_e2e.start_stack(compose)
        assert toolchain_e2e.internal(stack.book("book-a"), "inspect", {}) == {"ok": 1}
        assert toolchain_e2e.internal(
            stack.book("book-b"), "search", {"query": "x"}
        ) == {"ok": 2}
        assert len(procs) == 1
        compose("stop", "app")
        # A subsequent call after stop spawns a fresh worker, closed before teardown.
        assert toolchain_e2e.internal(stack.book("book-c"), "check", {}) == {"ok": 3}

    assert len(procs) == 2
    for cmd in popen_cmds:
        assert cmd[-7:-1] == ["exec", "-T", "app", "python", "-u", "-c"]
    assert [json.loads(line) for line in procs[0].written] == [
        ["book-a", "inspect", {}],
        ["book-b", "search", {"query": "x"}],
    ]
    assert [json.loads(line) for line in procs[1].written] == [
        ["book-c", "check", {}],
    ]
    stop_idx = events.index("run:stop app")
    assert events.index("worker_close") < stop_idx
    down_idx = next(i for i, item in enumerate(events) if "rmi local" in item)
    last_close_idx = len(events) - 1 - events[::-1].index("worker_close")
    assert last_close_idx < down_idx


class _BlockingStdout:
    def __init__(self, release: threading.Event):
        self._release = release
        self.closed = False

    def readline(self) -> str:
        self._release.wait(timeout=2)
        return ""

    def close(self) -> None:
        self.closed = True


class _StallingWorkerProcess:
    def __init__(self, events: list[str]):
        self.events = events
        self._release = threading.Event()
        self._closed = False
        self.stdin = _RecordingStdin([], lambda: events.append("stdin_close"))
        self.stdout = _BlockingStdout(self._release)
        self.stderr = io.StringIO("")

    def poll(self):
        return -15 if self._closed else None

    def wait(self, timeout=None):
        self.events.append("worker_wait")
        return -15

    def terminate(self):
        self._closed = True
        self.events.append("worker_terminate")
        self._release.set()


def test_persistent_worker_times_out_and_terminates_stalled_call(monkeypatch, tmp_path):
    events: list[str] = []
    proc = _StallingWorkerProcess(events)
    monkeypatch.setattr(toolchain_e2e.subprocess, "Popen", lambda *a, **kw: proc)

    worker = toolchain_e2e.WorkspaceWorker(
        lambda: ["docker", "compose", "exec", "-T", "app", "python"],
        cwd=tmp_path,
        env={},
        timeout=0.05,
    )
    with pytest.raises(TimeoutError, match="timed out"):
        worker.call("book-stalled", "check", {})

    assert "worker_terminate" in events
    assert "stdin_close" in events
    assert "worker_wait" in events
    assert proc.stdout.closed
    assert proc.stderr.closed
