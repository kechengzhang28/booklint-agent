"""Select CI checks from the actual merge or push diff. Unknown inputs run everything."""

import os
import subprocess

ALL = {"docs", "frontend", "backend", "evaluation", "docker", "storage", "full"}


def checks(path):
    if path.startswith("docs/") or path == ".github/workflows/docs.yml":
        return {"docs"}
    if ("/" not in path and path.endswith(".md")) or path.startswith(
        (".github/ISSUE_TEMPLATE/", ".github/PULL_REQUEST_TEMPLATE.md")
    ):
        return set()
    if path in {
        "frontend/package.json",
        "frontend/pnpm-lock.yaml",
        "evaluation/pyproject.toml",
    }:
        return ALL
    if path == "config/settings.example.toml":
        return {"backend", "evaluation"}
    if path.startswith("frontend/"):
        return {"frontend"}
    if path.startswith(("evaluation/", "config/")):
        return {"evaluation"}
    if path.startswith(
        ("backend/src/booklint/agent/", "backend/src/booklint/scheduler/")
    ):
        return {"backend", "evaluation"}
    if path.startswith(
        (
            "backend/tests/fixtures/",
            "backend/tests/toolchain_e2e",
            "backend/tests/storage_e2e",
            "backend/tests/test_e2e_compose",
        )
    ):
        return ALL
    if path.startswith("backend/tests/"):
        return {"backend"}
    if path.startswith(("backend/src/", "cases/")):
        jobs = {"backend", "evaluation", "docker"}
        if path.startswith("backend/src/booklint/app.py"):
            jobs.add("frontend")
        if path.startswith(
            (
                "backend/src/booklint/storage/",
                "backend/src/booklint/migrate.py",
                "backend/src/booklint/library.py",
                "backend/src/booklint/workspace.py",
            )
        ):
            jobs.add("storage")
        return jobs
    return ALL


def selected():
    event = os.environ["GITHUB_EVENT_NAME"]
    if event not in {"push", "pull_request"}:
        return ALL
    # For PRs checkout uses the synthetic merge commit. Compare to its base parent.
    base = "HEAD^1" if event == "pull_request" else os.environ["BEFORE"]
    if base.strip("0") == "":
        return ALL
    # A force push can leave the previous commit unreachable.
    diff = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", base, "HEAD"],
        check=False,
        stdout=subprocess.PIPE,
    )
    if diff.returncode:
        return ALL
    paths = diff.stdout.split(b"\0")
    return set().union(*(checks(os.fsdecode(path)) for path in paths if path))


if __name__ == "__main__":
    print("jobs=" + ",".join(sorted(selected())))
