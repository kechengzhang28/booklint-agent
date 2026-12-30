import json
import re
import subprocess
import threading
import time
from pathlib import Path

import httpx
import typer
from filelock import FileLock

from .books import OUT, ROOT, Answers, digest, read, save
from .capture import capture_usage, collect
from .config import Config, models, plan, source
from .drivers import Driver
from .environment import clean_env, connect, docker, identifier_for, prepare, start
from .queue import dispatch
from .scenarios import perform
from .semantic import settings


def project(name):
    if not re.fullmatch(r"\d{8}-\d{6}-[\w-]+", name):
        raise ValueError("Unsupported experiment")
    path = OUT / name
    if (
        path.is_symlink()
        or not (path / "manifest.json").is_file()
        or read(path / "manifest.json").get("format") != 2
    ):
        raise ValueError("Unsupported experiment")
    return path


def totals(row):
    calls = list(row.get("usage") or [{}])

    def total(field):
        if not calls or any(c.get(field) is None for c in calls):
            return None
        return sum(int(c[field]) for c in calls)

    known = [
        int(value)
        for c in calls
        for key in ("input_tokens", "output_tokens")
        if (value := c.get("known_" + key, c.get(key))) is not None
    ]
    a, b = total("input_tokens"), total("output_tokens")
    return {
        "known_tokens": sum(known) if known else None,
        "tokens": int(a + b) if None not in (a, b) else None,
    }


def verify(data):
    for n, h in data["hashes"].items():
        if digest(source(n).read_bytes()) != h:
            raise ValueError("Input changed: " + n)


def run(config: str):
    launch(plan(config))


def rerun(name: str, failed: bool = False):
    folder = project(name)
    data = read(folder / "manifest.json")
    rows = loadrows(folder)
    if read(folder / "state.json")["status"] != "finished" or len(rows) != len(
        data["tasks"]
    ):
        raise ValueError("Experiment unfinished")
    selected = sorted(
        r["index"]
        for r in rows
        if not failed or r["status"] in ("failed", "timeout", "interrupted")
    )
    if not selected:
        raise ValueError("No matching runs")
    cfg = Config.model_validate(data["config"]).model_dump()
    jobs = [data["tasks"][i] for i in selected]
    launch(
        {
            "format": 2,
            "parent": name,
            "answers": data["answers"],
            "original_indices": selected,
            "config": cfg,
            "models": models(cfg),
            "tasks": jobs,
            "hashes": {n: data["hashes"][n] for t in jobs for n in t["books"]},
        }
    )


def allocate(name):
    stem = time.strftime("%Y%m%d-%H%M%S-") + name
    if not re.fullmatch(r"[\w-]{1,64}", name):
        raise ValueError("Invalid experiment name")
    i = 1
    while True:
        folder = OUT / (stem if i == 1 else f"{stem}-{i}")
        try:
            folder.mkdir(parents=True)
        except FileExistsError:
            i += 1
        else:
            return folder


def snapshots(data, base=None):
    payloads = {}
    for code in data["hashes"]:
        if base:
            entry = data["answers"][code]
            if entry is None:
                continue
            path = base / "answers" / Path(*code.split(":")) / "errors.json"
        else:
            if ":" not in code:
                continue
            path = source(code).with_name("errors.json")
            if not path.exists():
                continue
        content = path.read_bytes()
        if base and digest(content) != entry["sha256"]:
            raise ValueError("Changed answer snapshot: " + code)
        Answers.model_validate_json(content)
        payloads[code] = content
    return payloads


def freeze(data, folder, files):
    data["answers"] = {n: None for n in data["hashes"]}
    for code, content in files.items():
        path = folder / "answers" / Path(*code.split(":")) / "errors.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        data["answers"][code] = {
            "path": path.relative_to(folder).as_posix(),
            "sha256": digest(content),
        }


def launch(data):
    verify(data)
    files = snapshots(data, project(data["parent"]) if "parent" in data else None)
    folder = allocate(data["config"]["name"])
    freeze(data, folder, files)
    print(folder.name, flush=True)
    from booklint.tools.agent import agent_catalog

    data["tools_hash"] = digest(json.dumps(agent_catalog(), sort_keys=True).encode())
    data["commit"] = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    data["created"] = time.time()
    data["instructions_hash"] = digest(settings().instructions.encode())
    data["scenario_version"] = digest(
        (ROOT / "evaluation/booklint_eval/scenarios.py").read_bytes()
    )
    data["changes"] = subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, text=True
    ).splitlines()
    data["diff_hash"] = digest(
        subprocess.check_output(
            ["git", "diff", "HEAD", "--", "backend/src", "frontend/src", "evaluation"],
            cwd=ROOT,
        )
    )
    save(folder / "manifest.json", data)
    with FileLock(folder / "runner.lock", timeout=0):
        execute(folder, data)


def loadrows(folder):
    path = folder / "results.jsonl"
    return (
        [json.loads(s) for s in path.read_text(encoding="utf8").splitlines()]
        if path.exists()
        else []
    )


def consolidate(dest):
    """Keep independent sources until their embedded records round-trip."""
    for src, target, kind in [
        ("conversation.json", "events.jsonl", "conversation_snapshot"),
        ("model_calls.jsonl", "trace.jsonl", "model.usage"),
    ]:
        path = dest / src
        if not path.exists():
            continue
        values = (
            [read(path)]
            if src.endswith(".json")
            else [json.loads(line) for line in path.read_text("utf8").splitlines()]
        )
        with (dest / target).open("a+b") as out:
            position = out.tell()
            for value in values:
                row = (
                    {"event": kind, "data": value}
                    if kind == "model.usage"
                    else {"kind": kind, "payload": value}
                )
                out.write((json.dumps(row, ensure_ascii=False) + "\n").encode())
            out.seek(position)
            if [
                json.loads(line)["data" if kind == "model.usage" else "payload"]
                for line in out
            ] != values:
                raise ValueError("Incomplete export")
        path.unlink()


def worker(folder, data, i):
    job = data["tasks"][i]
    tenant = "run" + str(i)
    name = "ble-" + identifier_for(folder) + "-" + tenant
    dest = folder / "runs" / tenant
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / "progress.json"
    previous = path.exists()
    row = (
        read(path)
        if previous
        else {
            "index": i,
            "started": time.time(),
            "status": "running",
            "task": job["name"],
        }
    )
    if row["status"] != "running":
        return row
    save(path, row)
    try:
        url = connect(name) if previous else start(folder, tenant)
        with Driver(url, data) as driver:
            row["max_children"] = (
                driver.client.get("sessions/settings/delegation")
                .raise_for_status()
                .json()["max_children"]
            )
            deadline = (
                time.monotonic()
                + data["config"]["execution"]["timeout"]
                - (time.time() - row["started"])
            )
            if previous and not row.get("session"):
                raise RuntimeError("Missing task binding")
            status = perform(driver, job, dest, row, deadline, folder / "stop")
            if job["interaction"] == "steer":
                row["unsent"] = len(job["messages"]) - 1 - len(row["steers"])
                if row["unsent"]:
                    row["reason"] = status
            row["status"] = status
            if status == "failed":
                row["error"] = driver.snapshot()[-1].get("error") or row.get(
                    "backend_status"
                )
            collect(driver, dest, job, row, folder, data["answers"])
        docker("cp", name + ":/tmp/booklint-events.jsonl", str(dest / "trace.jsonl"))
        if (
            docker(
                "exec",
                name,
                "python",
                "-c",
                "from pathlib import Path; print(int(Path('/tmp/booklint-events.incomplete').exists()))",
            )
            == "1"
        ):
            row["missing_events"] = True
        consolidate(dest)
        if (
            row.get("missing_events")
            or row.get("missing_usage")
            or row.get("incomplete")
        ):
            row["incomplete"] = True
        else:
            docker("rm", "-f", name)
    except Exception as exc:  # noqa: BLE001 - isolate each independent experiment worker
        if row.get("run"):
            # Keep the container for inspection when export fails, but stop billed work.
            try:
                with Driver(connect(name), data) as fallback:
                    row["stop_code"] = fallback.cancel(row["run"]).status_code
                    if row.get("session"):
                        fallback.session = row["session"]
                        capture_usage(fallback, dest, row)
            except (RuntimeError, OSError, subprocess.SubprocessError, httpx.HTTPError):
                row["stop_code"] = None
        row.update(
            status="interrupted" if previous else "failed",
            error=type(exc).__name__,
            incomplete=True,
        )
        if hasattr(exc, "response"):
            row["http"] = exc.response.status_code
        print(tenant, type(exc).__name__, flush=True)
    row.update(elapsed=time.time() - row["started"], **totals(row))
    save(path, row)
    return row


def execute(folder, data, resuming=False):
    cfg = data["config"]
    rows = loadrows(folder)
    statefile = folder / "state.json"
    state = read(statefile) if resuming else {"seconds": 0}
    starttime = time.monotonic() - state["seconds"]
    state.update(status="running")
    save(statefile, state)
    if not state.get("prepared"):
        prepare(folder)
        state["prepared"] = True
        save(statefile, state)
    lock = threading.Lock()

    def blocked():
        state["seconds"] = time.monotonic() - starttime
        return (folder / "stop").exists()

    def work(i):
        row = worker(folder, data, i)
        with lock:
            with (folder / "results.jsonl").open("a", encoding="utf8") as out:
                print(json.dumps(row, default=str, ensure_ascii=False), file=out)
            rows.append(row)
            print(i, row["status"], row["tokens"], flush=True)

    done = {r["index"] for r in rows}
    dispatch(
        [i for i in range(len(data["tasks"])) if i not in done],
        cfg["execution"]["concurrency"],
        work,
        blocked,
    )
    blocked()
    state["status"] = "finished" if len(rows) == len(data["tasks"]) else "paused"
    save(statefile, state)
    if state["status"] == "finished" and not any(r.get("incomplete") for r in rows):
        clean_env(folder)


def status(name: str = typer.Argument("")):
    for p in [project(name)] if name else sorted(OUT.glob("*/manifest.json")):
        folder = p.parent if p.is_file() else p
        if (
            not (folder / "state.json").exists()
            or read(folder / "manifest.json").get("format") != 2
        ):
            continue
        print(
            folder.name,
            read(folder / "state.json"),
            len(loadrows(folder)),
            "/",
            len(read(folder / "manifest.json")["tasks"]),
        )
        if name:
            for row in loadrows(folder):
                print(row["index"], row["task"], row["status"], row.get("error", ""))


def stop(name: str):
    folder = project(name)
    if read(folder / "state.json")["status"] == "running":
        (folder / "stop").touch()


def resume(name: str):
    folder = project(name)
    with FileLock(folder / "runner.lock", timeout=0):
        path = folder / "manifest.json"
        if read(folder / "state.json")["status"] == "finished":
            raise ValueError("Already finished")
        data = read(path)
        verify(data)
        snapshots(data, folder)
        (folder / "stop").unlink(missing_ok=True)
        execute(folder, data, True)


def clean(name: str):
    folder = project(name)
    if read(folder / "state.json")["status"] != "finished" or any(
        r.get("incomplete") for r in loadrows(folder)
    ):
        raise ValueError("Unfinished or incomplete export")
    clean_env(folder)
