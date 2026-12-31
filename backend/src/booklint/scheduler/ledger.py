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


def capacity(cur, tenant):
    # Serialize admissions and settings changes across all sessions of this tenant.
    cur.execute(
        "INSERT INTO agent_limits VALUES (%s,%s) ON CONFLICT DO NOTHING",
        (tenant, DEFAULT_LIMIT),
    )
    maximum = cur.execute(
        "SELECT max_children FROM agent_limits WHERE tenant_id=%s FOR UPDATE",
        (tenant,),
    ).fetchone()["max_children"]
    active = cur.execute(
        """SELECT count(*) AS active FROM agent_runs r
        CROSS JOIN LATERAL jsonb_each(r.team->'tasks') t
        WHERE r.tenant_id=%s AND r.status='running' AND r.expires>clock_timestamp()
          AND r.team->>'child_lease'=r.lease::text
          AND t.value->-1->>'status' IN ('queued','running')""",
        (tenant,),
    ).fetchone()["active"]
    return maximum, active


def rejection(maximum, active):
    if not maximum:
        return failure("delegation_disabled")
    if active >= maximum:
        return failure(
            "subagent_limit_reached", max_children=maximum, active_children=active
        )
    return None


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
        with self.store.cursor() as cur, self._change(cur, check_book) as data:
            yield data

    @contextmanager
    def _change(self, cur, check_book=None):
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

    def recover(self):
        # A paused or expired parent releases capacity. Reacquire only for live rounds.
        with self.store.cursor() as cur, self._change(cur) as (team, _):
            pending = {
                k: rounds[-1]
                for k, rounds in team["tasks"].items()
                if rounds[-1]["status"] in ACTIVE
            }
            lease = str(self.run.lease)
            if not pending or team.get("child_lease") == lease:
                return pending
            maximum, active = capacity(cur, self.store.tenant)
            team["child_lease"] = lease
            admitted = {}
            for key, item in pending.items():
                error = rejection(maximum, active)
                if error:
                    team["notice"] += 1
                    item.update(
                        status="failed", notice=team["notice"], error=error["error"]
                    )
                else:
                    admitted[key] = item
                    active += 1
            return admitted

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
        with self.store.cursor() as cur, self._change(cur) as (team, _):
            if op in team["ops"]:
                return team["ops"][op]
            if action == "delegate":
                if not book_ids or not set(book_ids) <= set(self.run.book_ids):
                    return failure("book_out_of_scope")
                task_id = identifier()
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
                if latest["status"] in ACTIVE:
                    latest["messages"].append(goal)
                    return remember(team, op, task_id, latest)
                scope = latest["scope"]
                book_ids = latest["book_ids"]
            error = rejection(*capacity(cur, self.store.tenant))
            if error:
                team["ops"][op] = error
                return error
            team["child_lease"] = str(self.run.lease)
            item = dict(
                run_id=identifier(),
                goal=goal,
                book_ids=list(dict.fromkeys(book_ids)),
                scope=scope,
                context=context,
                status="running",
                messages=[],
                seen=seen,
                proposals=[],
            )
            team["tasks"].setdefault(task_id, []).append(item)
            return remember(team, op, task_id, item)


def remember(team, op, key, item):
    result = dict(ok=True, task_id=key, run_id=item["run_id"], status=item["status"])
    team["ops"][op] = result
    return result
