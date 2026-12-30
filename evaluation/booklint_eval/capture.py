import difflib
import json

import httpx
from booklint.agent.local_trace import scrub
from booklint.epub.container import open_container, parse
from lxml.etree import XMLSyntaxError

from .books import read, save
from .config import source


def changes(before, after):
    result = {}
    with open_container(before) as a, open_container(after) as b:
        for n in sorted(set(a.namelist()) | set(b.namelist())):
            if n not in b.namelist():
                result[n] = "removed"
                continue
            if n not in a.namelist():
                result[n] = "added"
                continue
            old = a.read(n)
            new = b.read(n)
            if old == new:
                continue
            try:
                result[n] = list(
                    difflib.unified_diff(
                        old.decode().splitlines(True), new.decode().splitlines(True)
                    )
                )
            except UnicodeDecodeError:
                result[n] = "binary"
    return result


def losses(before, after, delta):
    # A missing paragraph may be an intentional edit. Keep coordinates for review.
    findings = []
    with open_container(before) as a, open_container(after) as b:
        for path in delta:
            if not path.endswith((".xhtml", ".html")) or path not in a.namelist():
                continue
            try:
                old = parse(a.read(path))
                text = (
                    "".join(parse(b.read(path)).itertext())
                    if path in b.namelist()
                    else ""
                )
            except (XMLSyntaxError, ValueError):
                findings.append({"path": path, "unparsed": True})
                continue
            for index, p in enumerate(old.findall(".//{*}p")):
                value = "".join(p.itertext()).strip()
                if value and value not in text:
                    findings.append(
                        {"path": path, "paragraph": index, "characters": len(value)}
                    )
    return findings


def evidence(path, output, summary=""):
    file = path.with_name("errors.json")
    if path.name != "input.epub" or not file.exists():
        return []
    rows = []
    with open_container(output) as z:
        for e in read(file)["errors"]:
            text = z.read(e["path"]).decode() if e["path"] in z.namelist() else ""
            context = e["context"]
            original = context in text
            alternative = any(
                context.replace(e["original"], alt, 1) in text
                for alt in e.get("expected", [])
                if alt != e["original"]
            )
            injected = context.replace(e["original"], e["injected"], 1) in text
            rows.append(
                {
                    "id": e["id"],
                    "confirmed": e["confirmed"],
                    "detected": True
                    if e["injected"] in summary and len(e["injected"]) >= 3
                    else None,
                    "status": "restored"
                    if original and not injected
                    else "accepted"
                    if alternative and not injected
                    else "unchanged"
                    if injected and not original
                    else "unknown",
                }
            )
    return rows


def capture_usage(d, folder, state):
    rows = (
        d.client.get("sessions/usage", params={"session_id": d.session})
        .raise_for_status()
        .json()
    )
    state["usage"] = [row["usage"] or {} for row in rows]
    if d.cfg["capture"]["level"] != "minimal":
        with (folder / "model_calls.jsonl").open("w", encoding="utf8") as out:
            for row in rows:
                for call in row["model_calls"]:
                    print(json.dumps(call, ensure_ascii=False), file=out)


def collect(d, folder, task, state):
    runs = d.snapshot()
    try:
        capture_usage(d, folder, state)
    except httpx.HTTPError:
        state["missing_usage"] = True
        state["usage"] = [
            ((r.get("result") or {}).get("report") or {}).get("usage", {}) for r in runs
        ]
    if d.cfg["capture"]["level"] != "minimal":
        save(folder / "conversation.json", scrub(runs))
        try:
            with (folder / "business.jsonl").open("w", encoding="utf8") as out:
                for event in d.events():
                    if event["kind"] == "reset":
                        state["missing_events"] = True
                    print(json.dumps(scrub(event), ensure_ascii=False), file=out)
        except httpx.HTTPError:
            state["missing_events"] = True
    state["turns"] = [
        {
            "status": r["status"],
            "mode": r["mode"],
            "autonomy": r["autonomy"],
            "tools": len((r.get("result") or {}).get("events", [])),
            "children": len(r.get("subtasks") or {}),
        }
        for r in runs
    ]
    for name, bid in zip(task["books"], runs[-1]["book_ids"], strict=True):
        path = source(name)
        before = path.read_bytes()
        after = d.export(bid)
        (folder / f"{bid}.epub").write_bytes(after)

        def check(data):
            response = d.client.post("epub/validate", content=data)
            return (
                response.json()
                if response.is_success
                else {"error": response.status_code}
            )

        delta = changes(before, after)
        summary = "\n".join(
            ((r.get("result") or {}).get("decision") or {}).get("summary", "")
            for r in runs
        )
        save(
            folder / f"{bid}.json",
            {
                "book": name,
                "before": check(before),
                "after": check(after),
                "changes": delta,
                "review_paragraphs": losses(before, after, delta),
                "errors": evidence(path, after, summary),
            },
        )
