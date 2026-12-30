"""Parent lease fences every child write, including checkpoint and decision replay."""

from contextlib import contextmanager
from uuid import uuid4

from psycopg.types.json import Jsonb

from .sessions import LostLeaseError

ACTIVE = {"queued", "running"}
DEFAULT_LIMIT = 3


def limit(store, value=None):
    with store.cursor() as cur:
        if value is not None:
            cur.execute(
                """INSERT INTO agent_limits VALUES(%s,%s) ON CONFLICT(tenant_id)
                DO UPDATE SET max_children=excluded.max_children""",
                (store.tenant, value),
            )
        row = cur.execute(
            "SELECT max_children FROM agent_limits WHERE tenant_id=%s", (store.tenant,)
        ).fetchone()
        return row["max_children"] if row else DEFAULT_LIMIT


def identifier():
    return uuid4().hex


def failure(error, **details):
    return dict(ok=False, error=error, **details)


def compact(team):
    tasks = []
    for key, rounds in team.get("tasks", {}).items():
        latest = rounds[-1]
        tasks.append(
            dict(
                task_id=key,
                **{
                    k: latest[k]
                    for k in (
                        "run_id",
                        "status",
                        "scope",
                        "book_ids",
                        "summary",
                        "coverage",
                        "error",
                        "snapshot",
                        "proposals",
                    )
                    if k in latest
                },
            )
        )
    pending = []
    for key, p in team.get("proposals", {}).items():
        count = len(p["batch"]["changes"]) - len(p.get("applied", []))
        if count:
            pending.append(
                dict(
                    proposal_id=key,
                    book_id=p.get("book_id"),
                    count=count,
                    applied=p.get("applied", []),
                    task_id=p["task_id"],
                    run_id=p["run_id"],
                )
            )
    return dict(tasks=tasks, pending=pending)


class Ledger:
    def __init__(self, store, run):
        self.store = store
        self.run = run
        self.key = (store.tenant, run.id)

    def operation_result(self, op):
        # Only the receipt is needed to detect a graph step replay.
        with self.store.cursor() as cur:
            row = cur.execute(
                """SELECT team->'ops'->%s::text AS reply FROM agent_runs
                WHERE tenant_id=%s AND id=%s AND status='running' AND lease=%s AND expires>clock_timestamp()""",
                (op, *self.key, self.run.lease),
            ).fetchone()
            if not row:
                raise LostLeaseError
            return row["reply"]

    def read(self):
        with self.store.cursor() as cur:
            row = cur.execute(
                """SELECT team FROM agent_runs WHERE tenant_id=%s AND id=%s
                AND status='running' AND lease=%s AND expires>clock_timestamp()""",
                (*self.key, self.run.lease),
            ).fetchone()
            if not row:
                raise LostLeaseError
            return row["team"]

    @contextmanager
    def change(self, *, check_book=None):
        with self.store.cursor() as cur:
            parent = self.store.inbox.owned(cur, self.run)
            if check_book:
                parent["library_version"] = cur.execute(
                    "SELECT current_version FROM books WHERE tenant_id=%s AND book_id=%s FOR SHARE",
                    (self.store.tenant, check_book),
                ).fetchone()["current_version"]
            team = cur.execute(
                "SELECT team FROM agent_runs WHERE tenant_id=%s AND id=%s", self.key
            ).fetchone()["team"]
            for name in ("tasks", "proposals", "ops", "waits"):
                team.setdefault(name, {})
            team.setdefault("draft", [])
            team.setdefault("notice", 0)
            before = compact(team)
            yield team, parent
            self.store._owned(cur, self.run, "team=%s", Jsonb(team))
            after = compact(team)
            if before != after:
                cur.execute(
                    "SELECT agent_emit(%s,%s,%s,'subtask',%s)",
                    (self.store.tenant, self.run.session_id, self.run.id, Jsonb(after)),
                )

    def checkpoint(self, key):
        with self.store.cursor() as cur:
            row = cur.execute(
                """SELECT snapshot FROM child_checkpoints WHERE tenant_id=%s
                AND parent_id=%s AND round_id=%s""",
                (*self.key, key),
            ).fetchone()
            return row["snapshot"] if row else None

    def save(self, run, snapshot):
        with self.store.cursor() as cur:
            self.store.inbox.owned(cur, self.run)
            cur.execute(
                """INSERT INTO child_checkpoints VALUES(%s,%s,%s,%s)
            ON CONFLICT(tenant_id,parent_id,round_id) DO UPDATE SET snapshot=excluded.snapshot""",
                (*self.key, str(run.id), Jsonb(snapshot)),
            )

    def command(
        self,
        op,
        action,
        seen,
        *,
        task_id=None,
        goal="",
        scope="",
        context="",
        book_ids=None,
    ):
        enabled = limit(self.store) > 0
        with self.change() as (team, parent):
            if op in team["ops"]:
                return team["ops"][op]
            if action == "delegate":
                if not book_ids or not set(book_ids) <= set(
                    self.run.book_ids or [self.run.book_id]
                ):
                    return failure("book_out_of_scope")
                if not enabled:
                    return failure("delegation_disabled")
                task_id = identifier()
                rounds = team["tasks"][task_id] = []
            else:
                rounds = team["tasks"].get(task_id)
                if not rounds:
                    return failure("unknown_task")
                latest = rounds[-1]
                if action == "cancel":
                    if latest["status"] in ACTIVE:
                        latest["status"] = "cancelled"
                        team["notice"] += 1
                        latest["notice"] = team["notice"]
                    return remember(team, op, task_id, latest)
                if latest["status"] == "cancelled":
                    return failure("task_cancelled")
                if not enabled:
                    return failure("delegation_disabled")
                if latest["status"] in ACTIVE:
                    latest["messages"].append(goal)
                    return remember(team, op, task_id, latest)
                scope = latest["scope"]
                book_ids = latest.get("book_ids", [self.run.book_id])
            item = dict(
                run_id=identifier(),
                goal=goal,
                book_ids=list(dict.fromkeys(book_ids)),
                scope=scope,
                context=context,
                status="queued",
                messages=[],
                seen=seen,
                proposals=[],
            )
            rounds.append(item)
            return remember(team, op, task_id, item)


def remember(team, op, key, item):
    result = dict(ok=True, task_id=key, run_id=item["run_id"], status=item["status"])
    team["ops"][op] = result
    return result
