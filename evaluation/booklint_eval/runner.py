import json, subprocess, time, threading, shutil
from uuid import uuid4
from decimal import Decimal
from .config import plan, source
from .books import OUT, ROOT, save, read, key, digest
from .environment import prepare, clean_env, start, connect, docker
from .queue import dispatch
from .drivers import Driver
from .scenarios import perform, observe
from .capture import collect


def project(name):
    path = OUT / key(name)
    if not (path / "manifest.json").exists():
        raise ValueError("No experiment")
    return path


def totals(row, models):
    calls = list(row.get("usage", []))
    for item in row.get("simulation", []):
        spec = models["simulated_user"]
        u = item["usage"] or {}
        if (
            spec["input_usd_per_million"] is not None
            and spec["output_usd_per_million"] is not None
        ):
            u["estimated_usd"] = (
                sum(
                    Decimal(spec[k + "_usd_per_million"]) * u.get(k + "_tokens", 0)
                    for k in ("input", "output")
                )
                / 1000000
            )
        calls.append(u)

    def total(field):
        if not calls or any(c.get(field) == None for c in calls):
            return None
        return sum(Decimal(str(c[field])) for c in calls)

    a, b = total("input_tokens"), total("output_tokens")
    return dict(
        tokens=int(a + b) if None not in (a, b) else None, cost=total("estimated_usd")
    )


def budget_hit(rows, limits, seconds):
    for name, field in [("max_tokens", "tokens"), ("max_cost_usd", "cost")]:
        cap = limits.get(name)
        if cap and (
            any(r.get(field) is None for r in rows)
            or sum(Decimal(str(r[field])) for r in rows) >= Decimal(str(cap))
        ):
            return name
    if limits.get("max_duration") and seconds >= limits["max_duration"]:
        return "max_duration"


def verify(data):
    for n, h in data["hashes"].items():
        if digest(source(n).read_bytes()) != h:
            raise ValueError("Input changed: " + n)


def run(
    config: str = "",
    books: str = "",
    repeat: int | None = None,
    from_baseline: str = "",
):
    if from_baseline:
        from .baseline import restore

        if config or books or repeat is not None:
            raise ValueError("Baseline parameters are frozen")
        return launch(restore(from_baseline))
    if not config:
        raise ValueError("Specify config or --from-baseline")
    launch(plan(config, books, repeat))


def launch(data):
    verify(data)
    folder = OUT / uuid4().hex[:16]
    folder.mkdir(parents=True)
    print(folder.name, flush=True)
    data["commit"] = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    data["created"] = time.time()
    save(folder / "manifest.json", data)
    execute(folder, data)


def loadrows(folder):
    path = folder / "results.jsonl"
    return (
        [json.loads(s) for s in path.read_text(encoding="utf8").splitlines()]
        if path.exists()
        else []
    )


def worker(folder, data, i):
    job = data["tasks"][i]
    tenant = "run" + str(i)
    name = "ble-" + folder.name + "-" + tenant
    dest = folder / "runs" / tenant
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / "progress.json"
    previous = path.exists()
    row = (
        read(path)
        if previous
        else dict(
            index=i, started=time.time(), status="running", scenario=job["scenario"]
        )
    )
    save(path, row)
    level = data["config"]["capture"]["level"]
    try:
        url = connect(name) if previous else start(folder, tenant, level)
        with Driver(url, data) as driver:
            deadline = (
                time.monotonic()
                + data["config"]["execution"]["timeout"]
                - (time.time() - row["started"])
            )
            if previous:
                driver.session = row.get("session")
                if not driver.session or not row.get("run"):
                    raise RuntimeError("Missing task binding")
                status = observe(
                    driver, job["scenario"], dest, row, deadline, folder / "stop"
                )
            else:
                status = perform(driver, job, dest, row, deadline, folder / "stop")
            row["status"] = status
            collect(driver, dest, job, row)
        if level != "minimal":
            docker(
                "cp", name + ":/tmp/booklint-events.jsonl", str(dest / "events.jsonl")
            )
        else:
            row.pop("goal", None)
        docker("rm", "-f", name)
    except Exception as exc:
        row.update(
            status="interrupted" if previous else "failed",
            error=type(exc).__name__,
            incomplete=True,
        )
        if hasattr(exc, "response"):
            row["http"] = exc.response.status_code
        print(tenant, type(exc).__name__, flush=True)
    row.update(elapsed=time.time() - row["started"], **totals(row, data["models"]))
    save(path, row)
    return row


def execute(folder, data, resuming=False):
    cfg = data["config"]
    rows = loadrows(folder)
    statefile = folder / "state.json"
    state = read(statefile) if resuming else dict(seconds=0)
    starttime = time.monotonic() - state["seconds"]
    state.update(status="running")
    save(statefile, state)
    if not resuming:
        prepare(folder)
    lock = threading.Lock()

    def blocked():
        state["seconds"] = time.monotonic() - starttime
        state["reason"] = budget_hit(rows, cfg["budget"], state["seconds"])
        save(statefile, state)
        return state["reason"] or (folder / "stop").exists()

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


def status(name: str = ""):
    for p in [project(name)] if name else sorted(OUT.glob("*/manifest.json")):
        folder = p.parent if p.is_file() else p
        print(
            folder.name,
            read(folder / "state.json"),
            len(loadrows(folder)),
            "/",
            len(read(folder / "manifest.json")["tasks"]),
        )
        if name:
            for row in loadrows(folder):
                print(
                    row["index"], row["scenario"], row["status"], row.get("error", "")
                )


def stop(name: str):
    folder = project(name)
    if read(folder / "state.json")["status"] == "running":
        (folder / "stop").touch()


def resume(name: str):
    folder = project(name)
    if read(folder / "state.json")["status"] == "finished":
        raise ValueError("Already finished")
    data = read(folder / "manifest.json")
    verify(data)
    (folder / "stop").unlink(missing_ok=True)
    execute(folder, data, True)


def retry(name: str, failed: bool = False, index: int | None = None):
    folder = project(name)
    data = read(folder / "manifest.json")
    selected = [
        r["index"]
        for r in loadrows(folder)
        if r["index"] == index or (failed and r["status"] == "failed")
    ]
    if not selected:
        raise ValueError("No matching attempts")
    data.update(
        parent=name,
        original_indices=selected,
        tasks=[data["tasks"][i] for i in selected],
    )
    launch(data)


def clean(name: str):
    folder = project(name)
    if read(folder / "state.json")["status"] != "finished" or any(
        r.get("incomplete") for r in loadrows(folder)
    ):
        raise ValueError("Unfinished or incomplete export")
    clean_env(folder)
