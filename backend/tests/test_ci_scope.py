"""Regression checks for path selection on pushes to main."""

import runpy
import subprocess
from pathlib import Path

import pytest

scope = runpy.run_path(str(Path(__file__).resolve().parents[2] / ".github/ci_scope.py"))
FULL = {"backend", "evaluation", "frontend", "docs", "docker", "storage", "full"}


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["README.md"], set()),
        (["frontend/package.json"], FULL),
        (["frontend/pnpm-lock.yaml"], FULL),
        (
            ["docs/package.json", "docs/pnpm-lock.yaml", "docs/pnpm-workspace.yaml"],
            {"docs"},
        ),
        (["config/settings.example.toml"], {"backend", "evaluation"}),
        (["evaluation/configs/full.yaml"], {"evaluation"}),
        (["backend/src/booklint/agent/models.py"], {"backend", "evaluation"}),
        (["frontend/src/App.tsx", "docs/testing.md"], {"frontend", "docs"}),
        (["backend/src/booklint/epub/read.py"], {"backend", "evaluation", "docker"}),
        (
            ["backend/src/booklint/storage/db.py"],
            {"backend", "evaluation", "docker", "storage"},
        ),
        (["unknown"], FULL),
    ],
)
def test_ci_scope(monkeypatch, paths, expected):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("BEFORE", "previous")

    def diff(args, **kwargs):
        assert args[-2:] == ["previous", "HEAD"]
        return subprocess.CompletedProcess(
            args, 0, stdout=b"\0".join(p.encode() for p in paths) + b"\0"
        )

    monkeypatch.setattr(subprocess, "run", diff)
    assert scope["selected"]() == expected
