"""Observed access across a task. Reads and searches never imply editorial completion."""

from collections import defaultdict

from ..epub import inspect_book


def _complete(segments):
    cursor = (1, 0)
    for start, end, total in sorted(segments):
        if start > cursor:
            break
        cursor = max(cursor, end)
        if cursor >= (total + 1, 0):
            return True
    return False


def read_ranges(events):
    pages = defaultdict(list)
    for event in events:
        if event["name"] != "read" or not event["ok"]:
            continue
        data = event["evidence"]
        if not data.get("chapter"):
            continue
        scope = (data["chapter"], data.get("path"), event["version"])
        cursor = data.get("next") or {"start": data["total"] + 1, "column": 0}
        pages[scope].append(
            (
                (data["start"], data["column"]),
                (cursor["start"], cursor["column"]),
                data["total"],
            )
        )
    complete = {key[0] for key, segments in pages.items() if _complete(segments)}
    return sorted(complete), sorted({key[0] for key in pages} - complete)


def book_events(key, outcome, team):
    events = [
        dict(event.model_dump(), source="main")
        for event in outcome.events
        if event.book_id == key
    ]
    for rounds in team.get("tasks", {}).values():
        for child in rounds:
            events.extend(
                dict(event, source="subagent", run_id=child["run_id"])
                for event in child.get("events", [])
                if event.get("book_id") == key
            )
    return events


def coverage(key, frame, events, team):
    try:
        chapters = inspect_book(frame.snapshot)["chapters"]
    except (ValueError, KeyError):
        chapters = []
    paths = {ch["path"]: i for i, ch in enumerate(chapters, 1)}
    edits = [r for r in team.get("draft", []) if r.get("book_id") == key]
    changed = {path: i for i, r in enumerate(edits, 1) for path in r["paths"]}
    complete, partial = read_ranges(events)
    reread = set()
    files = set()
    searches = 0
    for event in events:
        if not event["ok"]:
            continue
        data = event["evidence"]
        if event["name"] == "search":
            searches += 1
        if event["name"] != "read":
            continue
        path = data.get("path")
        if data.get("chapter"):
            paths.setdefault(path, data["chapter"])
            if (
                path in changed
                and data.get("revision", 0) >= changed[path]
                and not data.get("baseline")
            ):
                reread.add(paths[path])
        elif path:
            files.add(path)
    return dict(
        snapshot=frame.version,
        total=len(chapters) or None,
        observed=complete,
        partial=partial,
        modified=sorted({paths[p] for p in changed if p in paths}),
        reread=sorted(reread),
        files=sorted(files),
        searches=searches,
        failures=sum(not e["ok"] for e in events),
        evidence=events,
    )
