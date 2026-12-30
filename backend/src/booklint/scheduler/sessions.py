"""Tenant-bound session history and durable FIFO claims."""

from dataclasses import dataclass
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from ..storage import PostgresBookRepository
from .inbox import Inbox, locked, pending

LEASE_SECONDS = 45
MAX_ATTEMPTS = 3


class LostLeaseError(RuntimeError):
    pass


@dataclass(frozen=True)
class Run:
    id: UUID
    session_id: UUID
    book_id: str | None
    prompt: str
    mode: str
    model_id: str
    lease: UUID
    checkpoint: dict | None
    compression_model_id: str | None = None
    autonomy: str = "standard"
    reopen: bool = False
    subagent_model_id: str | None = None
    book_ids: list[str] | None = None
    deliveries: dict | None = None
    preferences: str = ""


class Sessions:
    def __init__(self, repo: PostgresBookRepository, tenant: str):
        self.repo = repo
        self.tenant = tenant
        self.inbox = Inbox(self)

    def cursor(self):
        return self.repo._tenant_cursor(self.tenant)

    def create(self, title):
        key = uuid4()
        with self.cursor() as cur:
            cur.execute(
                "INSERT INTO agent_sessions(tenant_id,id,title) VALUES(%s,%s,%s)",
                (self.tenant, key, title),
            )
        return key

    def sessions(self, query=""):
        with self.cursor() as cur:
            return cur.execute(
                """SELECT s.id,s.title,s.created_at,s.pinned,COALESCE(latest.created_at,s.created_at) AS activity,latest.status
                   FROM agent_sessions s LEFT JOIN LATERAL (
                   SELECT status,created_at FROM agent_runs r WHERE r.tenant_id=s.tenant_id AND r.session_id=s.id
                   ORDER BY ordinal DESC LIMIT 1) latest ON true
                   WHERE s.tenant_id=%s AND (strpos(lower(s.title),lower(%s))>0 OR EXISTS(
                   SELECT 1 FROM agent_runs r WHERE r.tenant_id=s.tenant_id AND r.session_id=s.id
                   AND strpos(lower(concat_ws(' ',r.prompt,r.result->'decision'->>'summary',r.instructions::text)),lower(%s))>0))
                   ORDER BY s.pinned DESC,activity DESC""",
                (self.tenant, query, query),
            ).fetchall()

    def history(self, key):
        return self.snapshot(key)["runs"]

    def snapshot(self, key):
        with self.cursor() as cur:
            row = cur.execute(
                "SELECT event_cursor,selected FROM agent_sessions WHERE tenant_id=%s AND id=%s FOR SHARE",
                (self.tenant, key),
            ).fetchone()
            if not row:
                raise LookupError
            runs = cur.execute(
                """SELECT id,started,COALESCE(checkpoint ? 'publication',false) AS publishing,book_ids,sent_books,access_request,grants,subagent_model_id,COALESCE(team->'tasks','{}'::jsonb) AS subtasks,COALESCE(team->'decisions','{}'::jsonb) AS decisions,autonomy,questions,instructions,
                CASE WHEN status='completed' THEN jsonb_array_length(instructions)
                ELSE COALESCE((checkpoint->'context'->>'seen')::int,0) END AS seen,
                book_id,prompt,mode,model_id,compression_model_id,
                COALESCE(checkpoint->'context'->'plan', result->'plan', '[]'::jsonb) AS plan,
                status,result,error,created_at FROM agent_runs WHERE tenant_id=%s AND session_id=%s ORDER BY ordinal""",
                (self.tenant, key),
            ).fetchall()
            return {
                "selected": row["selected"],
                "cursor": row["event_cursor"],
                "runs": runs,
            }

    def delete(self, key):
        with self.cursor() as cur:
            if not cur.execute(
                "DELETE FROM agent_sessions WHERE tenant_id=%s AND id=%s",
                (self.tenant, key),
            ).rowcount:
                raise LookupError

    def submit(
        self,
        key,
        book_id,
        prompt,
        mode,
        model_id,
        compression_model_id=None,
        autonomy="standard",
        request_id=None,
        subagent_model_id=None,
        book_ids=None,
        preferences="",
    ):
        run_id = uuid4()
        with self.cursor() as cur:
            # Serialize concurrent submissions before allocating their sequence numbers.
            session = cur.execute(
                "SELECT id,selected FROM agent_sessions WHERE tenant_id=%s AND id=%s FOR UPDATE",
                (self.tenant, key),
            ).fetchone()
            if not session:
                raise LookupError
            ids = list(
                dict.fromkeys(
                    book_ids
                    if book_ids is not None
                    else ([book_id] if book_id else session["selected"])
                )
            )
            book_id = ids[0] if ids else None
            if request_id:
                existing = cur.execute(
                    "SELECT id,sent_books,prompt,mode,autonomy,preferences FROM agent_runs WHERE tenant_id=%s AND session_id=%s AND request_id=%s",
                    (self.tenant, key, request_id),
                ).fetchone()
                if existing:
                    if (
                        existing["sent_books"],
                        existing["prompt"],
                        existing["mode"],
                        existing["autonomy"],
                        existing["preferences"],
                    ) != (ids, prompt, mode, autonomy, preferences):
                        raise LookupError
                    return existing["id"]
            from .scope import select_books

            select_books(cur, self.tenant, key, ids)
            cur.execute(
                """INSERT INTO agent_runs(tenant_id,id,session_id,book_id,prompt,mode,model_id,compression_model_id,autonomy,request_id,subagent_model_id,sent_books,book_ids,preferences)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    self.tenant,
                    run_id,
                    key,
                    book_id,
                    prompt,
                    mode,
                    model_id,
                    compression_model_id,
                    autonomy,
                    request_id,
                    subagent_model_id,
                    ids,
                    ids,
                    preferences,
                ),
            )
        return run_id

    def control(self, key, action):
        allowed, target = {
            "pause": (["queued", "running", "waiting"], "paused"),
            "resume": (["paused"], "queued"),
            "cancel": (["queued", "running", "waiting", "paused"], "cancelled"),
        }[action]
        with self.cursor() as cur:
            row = locked(cur, self.tenant, key)
            if row["status"] not in allowed:
                raise LookupError
            unanswered = pending(row["questions"])
            if (
                action == "resume"
                and unanswered
                and (row["reopen"] or any(q["wait"] for q in unanswered))
            ):
                target = "waiting"
            cur.execute(
                """UPDATE agent_runs SET status=%s, lease=NULL, expires=NULL,attempts=0,error=NULL,
                checkpoint=CASE WHEN %s='resume' THEN checkpoint #- '{context,guard}' ELSE checkpoint END
                WHERE tenant_id=%s AND id=%s""",
                (target, action, self.tenant, key),
            )
            if action == "cancel" and row["started"]:
                data = cur.execute(
                    "SELECT team FROM agent_runs WHERE tenant_id=%s AND id=%s",
                    (self.tenant, key),
                ).fetchone()["team"]
                for field in ("drafts", "draft", "frozen", "ops", "proposals"):
                    data.pop(field, None)
                for rounds in data.get("tasks", {}).values():
                    if rounds[-1]["status"] in {"queued", "running"}:
                        rounds[-1]["status"] = "cancelled"
                cur.execute(
                    "UPDATE agent_runs SET team=%s,checkpoint=NULL WHERE tenant_id=%s AND id=%s",
                    (Jsonb(data), self.tenant, key),
                )
                cur.execute(
                    """UPDATE agent_runs SET status='paused',error='predecessor_cancelled'
                WHERE tenant_id=%s AND session_id=%s AND ordinal>%s AND status='queued' AND NOT started""",
                    (self.tenant, row["session_id"], row["ordinal"]),
                )
        return target

    def claim(self):
        with self.cursor() as cur:
            cur.execute(
                """UPDATE agent_runs SET status='paused',error='restart_limit',lease=NULL,expires=NULL
                WHERE tenant_id=%s AND status='running' AND expires<=now() AND attempts>=%s""",
                (self.tenant, MAX_ATTEMPTS),
            )
            row = cur.execute(
                """WITH next AS (
                SELECT id FROM agent_runs r WHERE tenant_id=%s
                AND (status='queued' OR (status='running' AND expires<=now()))
                AND NOT EXISTS (SELECT 1 FROM agent_runs earlier
                    WHERE earlier.tenant_id=r.tenant_id AND earlier.session_id=r.session_id
                    AND earlier.ordinal<r.ordinal AND earlier.status IN ('queued','running','paused','waiting'))
                ORDER BY ordinal LIMIT 1 FOR UPDATE SKIP LOCKED)
                UPDATE agent_runs SET status='running',started=true,lease=%s,attempts=attempts+1,
                expires=now()+make_interval(secs=>%s)
                WHERE tenant_id=%s AND id=(SELECT id FROM next)
                RETURNING id,session_id,book_id,prompt,mode,model_id,lease,checkpoint,compression_model_id,autonomy,reopen,subagent_model_id,book_ids,deliveries,preferences""",
                (self.tenant, uuid4(), LEASE_SECONDS, self.tenant),
            ).fetchone()
            return Run(**row) if row else None

    def _owned(self, cur, run, assignment, value):
        from psycopg import sql

        # Only internal, fixed SET clauses are accepted here.
        query = sql.SQL("""UPDATE agent_runs SET {} WHERE tenant_id=%s AND id=%s
            AND lease=%s AND status='running' AND expires>clock_timestamp()""").format(
            sql.SQL(assignment)
        )
        if not cur.execute(query, (value, self.tenant, run.id, run.lease)).rowcount:
            raise LostLeaseError

    def heartbeat(self, run):
        with self.cursor() as cur:
            self._owned(
                cur, run, "expires=now()+make_interval(secs=>%s)", LEASE_SECONDS
            )

    def save(self, run, checkpoint):
        with self.cursor() as cur:
            self._owned(cur, run, "checkpoint=%s,reopen=false", Jsonb(checkpoint))

    def finish(self, cur, run, outcome):
        self._owned(
            cur,
            run,
            "result=%s,status='completed',checkpoint=NULL,lease=NULL,expires=NULL",
            Jsonb(outcome.model_dump(mode="json")),
        )

    def release(self, run):
        with self.cursor() as cur:
            self._owned(
                cur,
                run,
                "status=%s,attempts=attempts-1,lease=NULL,expires=NULL",
                "queued",
            )

    def pause_error(self, run, error):
        with self.cursor() as cur:
            self._owned(
                cur, run, "error=%s,status='paused',lease=NULL,expires=NULL", error
            )

    def previous(self, run):
        with self.cursor() as cur:
            return cur.execute(
                """SELECT prompt,instructions,result->'decision'->>'summary' AS summary FROM agent_runs
                WHERE tenant_id=%s AND session_id=%s AND book_ids=%s AND status='completed'
                ORDER BY ordinal""",
                (self.tenant, run.session_id, run.book_ids),
            ).fetchall()
