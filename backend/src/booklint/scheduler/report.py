"""Generate delivery records from persisted tool access and publication receipts."""

import json
from collections import defaultdict
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import psycopg
from psycopg.types.json import Jsonb

from ..agent.review import ReviewError, checked
from ..storage import BookNotFoundError, StorageError, VersionConflictError
from ..validation import CheckUnavailableError, RevisionRejectedError
from .access import book_events, coverage


def book_findings(key, team):
    return [
        dict(id=identifier, **item)
        for identifier, item in team.get("findings", {}).items()
        if item["book_id"] == key
    ]


def row_for(key, draft, outcome, team):
    frame = draft.live
    events = book_events(key, outcome, team)
    checks = [
        e for e in events if e["name"] == "check" and e["version"] == frame.version
    ]
    latest = next((e for e in reversed(checks) if e["ok"]), None)
    summary = latest["evidence"].get("summary", {}) if latest else {}
    counts = defaultdict(int)
    for p in team.get("proposals", {}).values():
        if p.get("book_id") == key:
            counts["proposed"] += len(p["batch"]["changes"])
            counts["applied"] += len(p.get("applied", []))
    return dict(
        book_id=key,
        title=frame.record.title,
        base=draft.base.version,
        version=frame.version,
        format=summary,
        coverage=coverage(key, frame, events, team),
        proposals=dict(counts),
        findings=book_findings(key, team),
        check_status="checked" if latest else "failed" if checks else "unchecked",
        status="checked" if latest else "unchecked",
        paths=[],
        eligible=bool(summary)
        and not summary.get("fatal")
        and not summary.get("error"),
    )


def publish_one(scheduler, run, state, outcome, draft, row, complete):
    key = draft.book.book_id
    base = draft.base.version

    def commit(cur, version, counts):
        if counts is not None:
            row.update(
                format=dict(total=counts[1], warning=counts[1], fatal=0, error=0),
                check_status="checked",
            )
        row.update(
            status="published" if version else "unchanged",
            version=version or base,
            paths=outcome.paths,
            eligible=bool(version),
        )
        complete(cur)

    if draft.changed:
        if not checked(state.events, key, draft.versions):
            raise ReviewError("missing_check")
        draft.publish(state, outcome, commit)
    else:
        if draft.book.space.load_book(draft.book.tenant, key).version != base:
            raise VersionConflictError("书库版本变化")
        with scheduler.store.cursor() as cur:
            complete(cur)


def task_data(team):
    data = team.ledger.read()
    for rounds in data.get("tasks", {}).values():
        for child in rounds:
            if "events" not in child:
                checkpoint = team.ledger.checkpoint(child["run_id"])
                child["events"] = (checkpoint or {}).get("events", [])
    return data


def mark_failure(row, exc):
    row.update(
        status="failed",
        error=type(exc).__name__,
        eligible=False,
        version=row["base"],
        paths=[],
    )
    if isinstance(exc, RevisionRejectedError):
        row["check_status"] = "rejected"
    elif isinstance(exc, CheckUnavailableError):
        row["check_status"] = "failed"


def publish(scheduler, run, state, outcome):
    from .usage import aggregate, read_calls

    team = state.team
    data = task_data(team)
    rows = dict(team.deliveries)
    keys = run.book_ids or []
    if "publication" not in (run.checkpoint or {}):
        scheduler.store.inbox.begin_publication(run, state.context.seen, outcome)

    def finish(cur):
        scheduler.store.inbox.guard(cur, run, state.context.seen)
        elapsed = cur.execute(
            "SELECT EXTRACT(EPOCH FROM clock_timestamp()-created_at) AS seconds FROM agent_runs WHERE tenant_id=%s AND id=%s",
            (scheduler.store.tenant, run.id),
        ).fetchone()
        calls = read_calls(cur, scheduler.store.tenant, [run.id]).get(run.id)
        outcome.report = dict(
            elapsed_seconds=round(float(elapsed["seconds"]), 2),
            books=[rows[key] for key in keys],
            usage=aggregate(calls or []),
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
                findings=book_findings(key, data),
                error=team.failed.get(key, "unavailable"),
                eligible=False,
            )
            continue
        row = rows[key] = row_for(key, draft, outcome, data)
        outcome.paths = []
        try:
            publish_one(
                scheduler,
                run,
                state,
                outcome,
                draft,
                row,
                lambda cur: save_receipt(cur, scheduler, run, state, rows, finish),
            )
        except (
            ValueError,
            StorageError,
            CheckUnavailableError,
            OSError,
            KeyError,
        ) as exc:
            mark_failure(row, exc)
            if len(keys) == 1:
                if isinstance(exc, (CheckUnavailableError, OSError)):
                    raise
                with scheduler.store.cursor() as cur:
                    finish(cur)
                return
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


def check_label(row):
    if row.get("check_status") == "rejected":
        return "修订版校验未通过"
    counts = row.get("format")
    if counts:
        return f"严重 {counts.get('fatal', 0)} · 错误 {counts.get('error', 0)} · 警告 {counts.get('warning', 0)}"
    return "执行失败" if row.get("check_status") == "failed" else "未检查当前版本"


def report_details(row):
    lines = []
    for doubt in row.get("doubts", []):
        lines.append(f"存疑 · {doubt['location']} · {doubt['reason']}")
    for item in row.get("findings", []):
        if item["status"] == "open":
            label = "存疑" if item["type"] == "doubt" else "未完成"
            lines.append(f"{label} · {item['location']} · {item['reason']}")
    record = row.get("coverage", {})
    if "partial" in record:
        lines.append(
            f"本轮完整读取 {len(record['observed'])} 章 · 部分读取 {len(record['partial'])} 章 · 搜索 {record['searches']} 次 · 源码读取 {len(record['files'])} 个文件"
        )
        lines.append(
            f"修改 {len(record['modified'])} 章 · 修改后重读 {len(record['reread'])} 章 · 工具失败 {record['failures']} 次"
        )
        lines.append(f"EPUBCheck · {check_label(row)} · 快照 `{record['snapshot']}`")
    elif record and not record.get("goals"):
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
    return lines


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
        lines.extend(report_details(row))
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
                result = runtime.space.export(runtime.store.tenant, key, row["version"])
            except BookNotFoundError:
                missed.append(dict(book_id=key, reason=404))
                continue
            except (CheckUnavailableError, StorageError, OSError, psycopg.Error):
                missed.append(dict(book_id=key, reason=503))
                continue
            except ValueError:
                missed.append(dict(book_id=key, reason=422))
                continue
            name = f"book-{index:03d}.epub"
            archive.writestr(name, result.data)
            files.append(dict(book_id=key, filename=name, version=row["version"]))
        archive.writestr("report.md", markdown(report))
        archive.writestr(
            "manifest.json",
            json.dumps(dict(files=files, omitted=missed), ensure_ascii=False, indent=2),
        )
    return output.getvalue()
