import time
from uuid import NAMESPACE_URL, uuid5

import httpx

from .books import save
from .capture import archive_events, restore_cursor


def answer(user):
    strategy = user["strategy"]
    return {
        "always_approve": "同意原任务范围内的修改",
        "always_reject": "不同意修改，请保留原文",
        "delegate": "请在原任务范围内自行决定",
        "no_response": None,
        "custom": user.get("reply"),
    }[strategy]


def perform(d, job, folder, row, deadline, stop):
    mode = "automatic" if job["mode"] == "auto" else job["mode"]
    path = folder / "progress.json"
    if row.get("session"):
        restore_cursor(folder, row)
        d.session = row["session"]
        d.mode = mode
        d.books = row["book_ids"]
        runs = d.snapshot()
        if not runs:
            raise RuntimeError("Uncertain submission")
        row.update(run=runs[-1]["id"], turn=len(runs) - 1)
    else:
        d.open(job, mode)
        row.update(session=d.session, book_ids=d.books, turn=0, steers=[], answered=[])
        save(path, row)
        row["run"] = d.send(job["messages"][0], job["permission"] == "report")
        save(path, row)
    while True:
        status = observe(d, job, folder, row, deadline, stop)
        i = row["turn"] + 1
        if (
            status != "completed"
            or job["interaction"] != "multi_turn"
            or i >= len(job["messages"])
            or stop.exists()
        ):
            return status
        if time.monotonic() >= deadline:
            return "timeout"
        row.update(
            run=d.send(job["messages"][i], job["permission"] == "report"), turn=i
        )
        save(path, row)


def observe(d, job, folder, row, deadline, stop):
    rid = row["run"]
    path = folder / "progress.json"
    while True:
        current = next(r for r in d.snapshot() if r["id"] == rid)
        status = current["status"]
        if status not in ("queued", "running", "waiting"):
            row["backend_status"] = status
            return status if status in ("completed", "cancelled") else "failed"
        if stop.exists() or time.monotonic() >= deadline:
            row["stop_code"] = d.cancel(rid).status_code
            return "cancelled" if stop.exists() else "timeout"
        archive_events(d, folder, row)
        if (
            job["interaction"] == "steer"
            and status == "running"
            and len(row["steers"]) + 1 < len(job["messages"])
        ):
            for ev in d.events(row.get("cursor", 0)):
                seq = ev["seq"]
                if ev["kind"] == "reset":
                    row["missing_events"] = True
                if (
                    ev["kind"] == "tool_start"
                    and ev["run_id"] == rid
                    and seq > row.get("cursor", 0)
                ):
                    i = len(row["steers"]) + 1
                    sent = time.time()
                    try:
                        d.message(
                            rid,
                            job["messages"][i],
                            message_id=str(uuid5(NAMESPACE_URL, f"{rid}:{seq}")),
                        )
                    except httpx.HTTPStatusError as exc:
                        if exc.response.status_code not in (404, 409):
                            raise
                        break
                    row["steers"].append({"seq": seq, "index": i, "time": sent})
                row["cursor"] = seq
                save(path, row)
                if len(row["steers"]) + 1 >= len(job["messages"]):
                    break
        for q in current["questions"]:
            if q.get("answer") or q["id"] in row["answered"]:
                continue
            text = answer(job["user"])
            if text:
                d.message(
                    rid,
                    text,
                    q["id"],
                    message_id=str(uuid5(NAMESPACE_URL, f"{rid}:question:{q['id']}")),
                )
                row["answered"].append(q["id"])
                save(path, row)
            elif status == "waiting":
                row["stop_code"] = d.cancel(rid).status_code
                row["waiting_observed"] = True
                return "completed"
        time.sleep(0.5)
