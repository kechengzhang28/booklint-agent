"""Unit tests for Docker Compose image reuse helpers in toolchain_e2e."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import toolchain_e2e


def record_subprocess(monkeypatch, *, workers=None):
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        if workers and ("stop" in cmd or "down" in cmd):
            assert workers[-1].poll() == 0, cmd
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


def test_worker_reuse_and_shutdown(monkeypatch, tmp_path_factory):
    # Exercise real pipe buffering and process shutdown without starting Docker.
    script = """
import json, sys
for count, line in enumerate(sys.stdin, 1):
    sys.stderr.write("x" * 262144)
    print(json.dumps({"result": [count, json.loads(line)]}), flush=True)
"""
    monkeypatch.delenv(toolchain_e2e.E2E_IMAGE_ENV, raising=False)
    processes = []
    calls = record_subprocess(monkeypatch, workers=processes)
    popen = toolchain_e2e.subprocess.Popen

    def start(cmd, **kwargs):
        assert cmd[-7:-1] == ["exec", "-T", "app", "python", "-u", "-c"]
        proc = popen([sys.executable, "-c", script], **kwargs)
        processes.append(proc)
        return proc

    monkeypatch.setattr(toolchain_e2e.subprocess, "Popen", start)
    with toolchain_e2e.isolated_stack(tmp_path_factory) as compose:
        stack = toolchain_e2e.start_stack(compose)
        for count, key in enumerate(("a", "b"), 1):
            params = {"query": key}
            assert toolchain_e2e.internal(stack.book(key), "search", params) == [
                count,
                [key, "search", params],
            ]
        compose("stop", "app")
        assert compose.internal("c", "check", {})["result"][0] == 1
    assert len(processes) == 2
    assert calls[-2][-2:] == ["stop", "app"]
    assert "down" in calls[-1]


def test_worker_timeout(tmp_path):
    worker = toolchain_e2e.WorkspaceWorker(
        lambda: [sys.executable, "-c", "import time; time.sleep(5)"],
        cwd=tmp_path,
        env=None,
        timeout=0.2,
    )
    proc = worker._ensure_process()
    try:
        with pytest.raises(TimeoutError, match="timed out"):
            worker.call("book", "check", {})
        assert worker._proc is None
        # A natural exit after sleep returns zero even if the watchdog fired.
        assert proc.returncode not in (None, 0)
        assert proc.stdin.closed and proc.stdout.closed
    finally:
        worker.close()
