"""Reconcile declarations with observed tool ranges. Never count a mere read as a decision."""

import json
from collections import defaultdict
from decimal import Decimal
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from ..agent.review import ReviewError
from ..epub import inspect_book
from ..library import download
from ..storage import StorageError


def ranges(events, chapters, goal=None):
    scanned = set()
    pages = defaultdict(list)
    for event in events:
        if not event["ok"]:
            continue
        data = event["evidence"]
        chapter = data.get("chapter")
        if (
            event["name"] == "search"
            and data.get("scope") == "content"
            and not data.get("path")
            and (goal is None or (data.get("query") and data["query"] in goal))
            and not data.get("truncated")
            and not data.get("skipped")
        ):
            scanned.update([chapter] if chapter else chapters)
        if event["name"] == "read" and chapter:
            first = (data["start"], data["column"])
            cursor = data.get("next")
            last = (
                (cursor["start"], cursor["column"])
                if cursor
                else (data["total"] + 1, 0)
            )
            pages[chapter].append((first, last, data["total"]))
    for chapter, segments in pages.items():
        pos = (1, 0)
        for start, end, total in sorted(segments):
            if start <= pos:
                pos = max(pos, end)
                if pos >= (total + 1, 0):
                    scanned.add(chapter)
    return scanned


def coverage(key, frame, outcome, team):
    try:
        chapters = set(range(1, len(inspect_book(frame.snapshot)["chapters"]) + 1))
    except (ValueError, KeyError):
        chapters = set()
    events = [
        e.model_dump()
        for e in outcome.events
        if e.book_id == key and e.version == frame.version
    ]
    children = {
        r["run_id"]: r
        for rounds in team.get("tasks", {}).values()
        for r in rounds
        if r["status"] == "completed"
    }
    goals = {}
    for claim in outcome.decision.coverage:
        if claim.book_id != key:
            continue
        matched = list(events)
        for rid in claim.child_runs:
            matched.extend(
                e
                for e in children.get(rid, {}).get("events", [])
                if e.get("book_id") == key and e.get("version") == frame.version
            )
        goal = goals.setdefault(
            claim.goal, dict(completed=set(), reasons=[], child_runs=[])
        )
        declared = set(claim.chapters)
        for rid in claim.child_runs:
            if rid in children:
                goal["child_runs"].append(rid)
                for item in children[rid].get("coverage", []):
                    if item["book_id"] == key and item["goal"] == claim.goal:
                        declared.update(item["chapters"])
        goal["completed"].update(
            declared & ranges(matched, chapters, claim.goal) & chapters
        )
        if claim.incomplete:
            goal["reasons"].append(claim.incomplete)
    for goal in goals.values():
        failed = {
            e["evidence"].get("chapter")
            for e in events
            if not e["ok"] and e["name"] in ("read", "search")
        }
        goal["failed"] = sorted((chapters & failed) - goal["completed"])
        goal["missing"] = sorted(chapters - goal["completed"] - failed)
        goal["completed"] = sorted(goal["completed"])
    return dict(
        snapshot=frame.version,
        total=len(chapters) or None,
        goals=goals,
        observed=sorted(ranges(events, chapters)),
        evidence=events,
    )


def feedback(state, text):
    from pydantic import ValidationError

    from ..agent.review import Decision, Outcome

    try:
        decision = Decision.model_validate_json(text)
    except ValidationError as exc:
        return [
            {"invalid_final_json": e["loc"], "expected": e["type"]}
            for e in exc.errors(include_input=False)[:6]
        ]
    requested = {key for key, ticket in decision.previews.items() if ticket}
    if decision.preview_id:
        requested.add(state.owners.get(decision.preview_id))
    requested.update(
        key for key, draft in state.team.drafts.items() if len(draft.frames) > 1
    )
    checked = {
        event.book_id for event in state.events if event.name == "check" and event.ok
    }
    gaps = [
        dict(book_id=k, missing_check=True)
        for k in state.team.drafts
        if k in requested - checked
    ]
    if not decision.coverage:
        return gaps[:16]
    data = state.team.ledger.read()
    outcome = Outcome(
        model_id="", base=state.base, decision=decision, calls=[], events=state.events
    )
    for key, draft in state.team.drafts.items():
        record = coverage(key, draft.frames[-1], outcome, data)
        for goal, detail in record["goals"].items():
            if (detail["missing"] or detail["failed"]) and not detail["reasons"]:
                gaps.append(
                    dict(
                        book_id=key,
                        goal=goal,
                        missing=detail["missing"][:30],
                        failed=detail["failed"][:30],
                    )
                )
    return gaps[:16]


def usage_report(outcome, team):
    calls = [c.model_dump() for c in outcome.calls + outcome.compression_calls]
    for rounds in team.get("tasks", {}).values():
        for item in rounds:
            calls.extend(item.get("calls", []) + item.get("compression_calls", []))
    result = {"calls": len(calls)}
    for field in ("input_tokens", "output_tokens"):
        values = [c.get(field) for c in calls]
        result[field] = (
            sum(Decimal(str(v)) for v in values)
            if values and None not in values
            else None
        )
    return result


def row_for(key, draft, outcome, team):
    frame = draft.frames[-1]
    checks = [
        e for e in outcome.events if e.book_id == key and e.name == "check" and e.ok
    ]
    latest = next((e for e in reversed(checks) if e.version == frame.version), None)
    summary = latest.evidence.get("summary", {}) if latest else {}
    counts = defaultdict(int)
    for p in team.get("proposals", {}).values():
        if p.get("book_id") == key:
            for status in p["states"]:
                counts[status] += 1
    return dict(
        book_id=key,
        title=frame.record.title,
        base=draft.frames[0].version,
        version=frame.version,
        format=summary,
        coverage=coverage(key, frame, outcome, team),
        proposals=dict(counts),
        doubts=[
            dict(location=d.location, reason=d.reason)
            for d in outcome.decision.doubts
            if d.book_id == key
        ],
        status="checked" if latest else "unchecked",
        paths=[],
        eligible=bool(summary)
        and not summary.get("fatal")
        and not summary.get("error"),
    )


def publish_one(scheduler, run, state, outcome, draft, row, ticket, complete):
    key = draft.book.book_id
    base = draft.frames[0].version

    def commit(cur, version):
        row.update(
            status="published" if version else "unchanged",
            version=version or base,
            paths=outcome.paths,
            eligible=bool(version),
        )
        complete(cur)

    def direct(cur, version, paths):
        outcome.paths = list(paths)
        commit(cur, version)

    if len(draft.frames) > 1 or ticket:
        if not any(
            e.name == "check" and e.ok and e.book_id == key for e in state.events
        ) and not (len(state.team.drafts) == 1 and state.checked):
            raise ReviewError("missing_check")
        if ticket and state.owners.get(ticket, run.book_id) != key:
            raise ReviewError("wrong_book")
        from dataclasses import replace

        scoped = replace(state, book=draft.book, base=base, checked=True)
        outcome.decision.preview_id = ticket
        if len(draft.frames) > 1:
            draft.publish(scoped, outcome, commit)
        else:
            scoped.save(ticket, direct)
    else:
        draft.book.load()
        with scheduler.store.cursor() as cur:
            complete(cur)


def publish(scheduler, run, state, outcome):
    from .usage import aggregate, read_calls

    team = state.team
    data = team.ledger.read()
    rows = dict(team.deliveries)
    keys = run.book_ids or []
    original = outcome.decision.preview_id

    def finish(cur):
        scheduler.store.inbox.guard(cur, run, state.context.seen)
        outcome.decision.preview_id = original
        elapsed = cur.execute(
            "SELECT EXTRACT(EPOCH FROM clock_timestamp()-created_at) AS seconds FROM agent_runs WHERE tenant_id=%s AND id=%s",
            (scheduler.store.tenant, run.id),
        ).fetchone()
        calls = read_calls(cur, scheduler.store.tenant, [run.id]).get(run.id)
        outcome.report = dict(
            elapsed_seconds=round(float(elapsed["seconds"]), 2),
            books=[rows[key] for key in keys],
            usage=aggregate(calls) if calls else usage_report(outcome, data),
            summary=outcome.decision.summary,
        )
        if len(keys) == 1 and rows[keys[0]]["status"] == "published":
            outcome.version = rows[keys[0]]["version"]
        if len(keys) != 1:
            outcome.paths = []
        scheduler.store.finish(cur, run, outcome)

    for key in keys:
        if key in rows:
            continue
        draft = team.drafts.get(key)
        if not draft:
            rows[key] = dict(
                book_id=key,
                status="failed",
                error=team.failed.get(key, "unavailable"),
                eligible=False,
            )
            continue
        row = rows[key] = row_for(key, draft, outcome, data)
        ticket = outcome.decision.previews.get(key)
        if original and state.owners.get(original, run.book_id) == key:
            ticket = original
        outcome.paths = []
        try:
            publish_one(
                scheduler,
                run,
                state,
                outcome,
                draft,
                row,
                ticket,
                lambda cur: save_receipt(cur, scheduler, run, state, rows, finish),
            )
        except (ValueError, StorageError, HTTPException, OSError, KeyError) as exc:
            row.update(
                status="failed",
                error=type(exc).__name__,
                eligible=False,
                version=row["base"],
                paths=[],
            )
            if len(keys) == 1:
                raise
        if len(keys) == 1:
            return
    with scheduler.store.cursor() as cur:
        finish(cur)


def save_receipt(cur, scheduler, run, state, rows, finish):
    if len(run.book_ids) == 1:
        finish(cur)
        return
    scheduler.store.inbox.guard(cur, run, state.context.seen)
    scheduler.store._owned(cur, run, "deliveries=%s", Jsonb(rows))


def markdown(report):
    states = {
        "failed": "处理失败",
        "published": "已发布",
        "unchecked": "未确认格式",
        "checked": "已检查格式",
        "unchanged": "未发布变更",
    }
    usage = report["usage"]
    lines = [
        "# BookLint 校对报告",
        report["summary"],
        "## 模型用量",
        f"总耗时（含排队和等待） {report.get('elapsed_seconds', '未知')} 秒",
        f"调用 {usage['calls']} 次 · 输入 {usage['input_tokens'] if usage['input_tokens'] is not None else '未知'} · 输出 {usage['output_tokens'] if usage['output_tokens'] is not None else '未知'} Token",
    ]
    if usage.get("missing_calls"):
        lines.append(
            f"用量不完整，{usage['missing_calls']} 次调用缺少数据。已知输入 {usage.get('known_input_tokens') if usage.get('known_input_tokens') is not None else '未知'}，已知输出 {usage.get('known_output_tokens') if usage.get('known_output_tokens') is not None else '未知'} Token。"
        )
    for row in report["books"]:
        lines.extend(
            [
                "## " + row.get("title", row["book_id"]),
                states[row["status"]]
                + " · "
                + ("可交付" if row["eligible"] else "不交付"),
                "书籍 ID `" + row["book_id"] + "`",
            ]
        )
        if row.get("error"):
            lines.append("失败原因 " + row["error"])
        if row.get("version"):
            lines.append("对应版本 `" + row["version"] + "`")
        if row.get("paths"):
            lines.append("涉及文件 " + "、".join(row["paths"]))
        for doubt in row.get("doubts", []):
            lines.append(f"存疑 · {doubt['location']} · {doubt['reason']}")
        record = row.get("coverage", {})
        if not record.get("goals"):
            lines.append("未声明章节检查范围。")
        for goal, item in record.get("goals", {}).items():
            lines.append(
                f"### {goal} · 已核实 {len(item['completed'])} / {record['total'] or '未知'} 章"
            )
            if item.get("failed"):
                lines.append("检查失败章节 " + "、".join(map(str, item["failed"])))
            if item["missing"]:
                lines.append("待核实章节 " + "、".join(map(str, item["missing"])))
            lines.extend(item["reasons"])
        lines.extend(
            [
                "### 检查证据和提案记录",
                "~~~json",
                json.dumps(row, ensure_ascii=False, indent=2),
                "~~~",
            ]
        )
    return "\n\n".join(lines)


def bundle(runtime, report, selected):
    if not selected or not set(selected) <= {row["book_id"] for row in report["books"]}:
        raise LookupError
    output = BytesIO()
    files = []
    missed = []
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for index, row in enumerate(report["books"], 1):
            key = row["book_id"]
            if key not in selected or not row["eligible"]:
                missed.append(
                    dict(
                        book_id=key,
                        reason="not_selected" if key not in selected else row["status"],
                    )
                )
                continue
            try:
                response = download(
                    key, runtime.store.tenant, runtime.space, row["version"]
                )
            except HTTPException as exc:
                missed.append(dict(book_id=key, reason=exc.status_code))
                continue
            name = f"book-{index:03d}.epub"
            archive.writestr(name, response.body)
            files.append(dict(book_id=key, filename=name, version=row["version"]))
        archive.writestr("report.md", markdown(report))
        archive.writestr(
            "manifest.json",
            json.dumps(dict(files=files, omitted=missed), ensure_ascii=False, indent=2),
        )
    return output.getvalue()
