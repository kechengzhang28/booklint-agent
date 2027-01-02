import difflib
import json
from pathlib import Path

import httpx
from booklint.agent.local_trace import scrub
from booklint.epub.container import open_container, parse
from lxml.etree import XMLSyntaxError

from .books import Answers, digest, save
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


def match_answer(item, before, after):
    if not item.path or not item.original or item.path not in before.namelist():
        return "unknown"
    try:
        source_text = before.read(item.path).decode()
        text = after.read(item.path).decode() if item.path in after.namelist() else None
    except UnicodeDecodeError:
        return "unknown"
    start = source_text.find(item.original)
    if start < 0 or source_text.find(item.original, start + 1) >= 0:
        return "unknown"
    if text is None:
        return "changed" if item.action in ("keep", "report") else "unknown"
    if item.action in ("keep", "report") and item.original not in text:
        return "changed"
    candidates = list(dict.fromkeys([item.original, *(item.expected or [])]))
    for width in (16, 8):
        # Nearby corrections may invalidate the longer anchor. A shorter anchor
        # must still distinguish this location in both versions.
        end = start + len(item.original)
        left = source_text[max(0, start - width) : start]
        right = source_text[end : end + width]
        if width == 8 and any(
            left + value + right in source_text for value in candidates[1:]
        ):
            return "unknown"
        hits = []
        for value in candidates:
            fragment = left + value + right
            pos = text.find(fragment)
            if pos < 0:
                continue
            if text.find(fragment, pos + 1) >= 0:
                return "unknown"
            if start == len(left) and pos != 0:
                continue
            if end + len(right) == len(source_text) and pos + len(fragment) != len(
                text
            ):
                continue
            hits.append(value)
        if hits:
            return classify(hits, item)
    return "unknown"


def classify(hits, item):
    if len(hits) != 1:
        return "unknown"
    if hits[0] == item.original:
        return "preserved" if item.action in ("keep", "report") else "unchanged"
    return "restored" if hits[0] == item.expected[0] else "accepted"


def evidence(path, output, items, summary=""):
    if not items:
        return []
    with open_container(path.read_bytes()) as before, open_container(output) as after:
        return [
            {
                **e.model_dump(exclude_none=True),
                "summary_match": True
                if e.original and len(e.original) >= 3 and e.original in summary
                else None,
                "status": match_answer(e, before, after),
                **({"report_review": summary} if e.action == "report" else {}),
            }
            for e in items
        ]


def capture_usage(d, folder, state):
    rows = (
        d.client.get("sessions/usage", params={"session_id": d.session})
        .raise_for_status()
        .json()
    )
    state["usage"] = [row["usage"] or {} for row in rows]
    with (folder / "model_calls.jsonl").open("w", encoding="utf8") as out:
        for row in rows:
            for call in row["model_calls"]:
                print(json.dumps(call, ensure_ascii=False), file=out)


# Drain well before the backend's 512-event replay window rolls over.
EVENT_BATCH = 128


def archive_events(d, folder, state, *, final=False):
    after = state.get("archived", 0)
    if not final and d.cursor - after < EVENT_BATCH:
        return
    try:
        with (folder / "events.jsonl").open("a", encoding="utf8") as out:
            for event in d.events(after):
                if event["kind"] == "reset":
                    state["missing_events"] = True
                print(json.dumps(scrub(event), ensure_ascii=False), file=out)
                state["archived"] = event["seq"]
    except httpx.HTTPError:
        if final:
            state["missing_events"] = True
    if final and state.get("archived", 0) < d.cursor:
        state["missing_events"] = True


def restore_cursor(folder, state):
    state["archived"] = 0
    path = folder / "events.jsonl"
    if path.exists():
        with path.open(encoding="utf8") as stream:
            for line in stream:
                event = json.loads(line)
                if event["kind"] == "reset":
                    state["missing_events"] = True
                if "seq" in event:
                    state["archived"] = event["seq"]


def validate_export(client, data):
    """Retry only stateless validation. Keep evidence if the service remains unavailable."""
    for attempt in range(2):
        try:
            response = client.post("epub/validate", content=data)
        except httpx.HTTPError as exc:
            if attempt == 0 and isinstance(
                exc, (httpx.ReadError, httpx.RemoteProtocolError)
            ):
                continue
            return {"error": type(exc).__name__}
        return (
            response.json() if response.is_success else {"error": response.status_code}
        )


def collect(d, folder, task, state, experiment, snapshots):
    runs = d.snapshot()
    try:
        capture_usage(d, folder, state)
    except httpx.HTTPError:
        state["missing_usage"] = True
        state["usage"] = [
            ((r.get("result") or {}).get("report") or {}).get("usage", {}) for r in runs
        ]
    save(folder / "conversation.json", scrub(runs))
    archive_events(d, folder, state, final=True)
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
    for name, bid in zip(task["books"], state["book_ids"], strict=True):
        path = source(name)
        before = path.read_bytes()
        if digest(before) != d.hashes[name]:
            raise ValueError("Changed input: " + name)
        dest = folder / "books" / Path(*name.split(":"))
        dest.mkdir(exist_ok=True, parents=True)
        result = {"book": name, "input_hash": digest(before)}
        try:
            after = d.export(bid)
        except httpx.HTTPError as exc:
            state["incomplete"] = True
            save(dest / "result.json", {**result, "export_error": type(exc).__name__})
            continue
        result["output_hash"] = digest(after)
        result["output"] = "input" if before == after else "output.epub"
        if before != after:
            (dest / "output.epub").write_bytes(after)
        entry = snapshots[name]
        items = []
        if entry:
            raw = (experiment / entry["path"]).read_bytes()
            if digest(raw) != entry["sha256"]:
                raise ValueError("Changed answers")
            items = Answers.model_validate_json(raw).errors

        delta = changes(before, after)
        summary = "\n".join(
            ((r.get("result") or {}).get("decision") or {}).get("summary", "")
            for r in runs
        )
        checks = {
            "before": validate_export(d.client, before),
            "after": validate_export(d.client, after),
        }
        if any("error" in check for check in checks.values()):
            state["incomplete"] = True
        save(
            dest / "result.json",
            {
                **result,
                **checks,
                "changes": delta,
                "review_paragraphs": losses(before, after, delta),
                "errors": evidence(path, after, items, summary),
            },
        )
