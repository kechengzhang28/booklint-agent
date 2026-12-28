"""Tenant-bound session history and durable FIFO claims."""

from dataclasses import dataclass
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from ..storage import PostgresBookRepository

LEASE_SECONDS = 45
MAX_ATTEMPTS = 3


class LostLeaseError(RuntimeError):
    pass


@dataclass(frozen=True)
class Run:
    id: UUID
    session_id: UUID
    book_id: str
    prompt: str
    mode: str
    model_id: str
    lease: UUID
    checkpoint: dict | None
    compression_model_id: str | None = None


class Sessions:
    def __init__(self, repo: PostgresBookRepository, tenant: str):
        self.repo = repo
        self.tenant = tenant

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

    def sessions(self):
        with self.cursor() as cur:
            return cur.execute(
                "SELECT id,title,created_at FROM agent_sessions WHERE tenant_id=%s ORDER BY created_at DESC",
                (self.tenant,),
            ).fetchall()

    def history(self, key):
        with self.cursor() as cur:
            if not cur.execute(
                "SELECT id FROM agent_sessions WHERE tenant_id=%s AND id=%s",
                (self.tenant, key),
            ).fetchone():
                raise LookupError
            return cur.execute(
                """SELECT id,book_id,prompt,mode,model_id,compression_model_id,COALESCE(checkpoint->'context'->'plan', result->'plan', '[]'::jsonb) AS plan,status,result,error,created_at
                FROM agent_runs WHERE tenant_id=%s AND session_id=%s ORDER BY ordinal""",
                (self.tenant, key),
            ).fetchall()

    def delete(self, key):
        with self.cursor() as cur:
            if not cur.execute(
                "DELETE FROM agent_sessions WHERE tenant_id=%s AND id=%s",
                (self.tenant, key),
            ).rowcount:
                raise LookupError

    def submit(self, key, book_id, prompt, mode, model_id, compression_model_id=None):
        run_id = uuid4()
        with self.cursor() as cur:
            # Serialize concurrent submissions before allocating their sequence numbers.
            if not cur.execute(
                "SELECT id FROM agent_sessions WHERE tenant_id=%s AND id=%s FOR UPDATE",
                (self.tenant, key),
            ).fetchone():
                raise LookupError
            if not cur.execute(
                "SELECT 1 FROM books WHERE tenant_id=%s AND book_id=%s",
                (self.tenant, book_id),
            ).fetchone():
                raise LookupError
            cur.execute(
                """INSERT INTO agent_runs(tenant_id,id,session_id,book_id,prompt,mode,model_id,compression_model_id)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    self.tenant,
                    run_id,
                    key,
                    book_id,
                    prompt,
                    mode,
                    model_id,
                    compression_model_id,
                ),
            )
        return run_id

    def control(self, key, action):
        allowed, target = {
            "pause": (["queued", "running"], "paused"),
            "resume": (["paused"], "queued"),
            "cancel": (["paused", "running", "queued"], "cancelled"),
        }[action]
        with self.cursor() as cur:
            if not cur.execute(
                """UPDATE agent_runs SET status=%s, lease=NULL, expires=NULL,attempts=0,error=NULL
                WHERE tenant_id=%s AND id=%s AND status=ANY(%s)""",
                (target, self.tenant, key, allowed),
            ).rowcount:
                raise LookupError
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
                    AND earlier.ordinal<r.ordinal AND earlier.status IN ('queued','running','paused'))
                ORDER BY ordinal LIMIT 1 FOR UPDATE SKIP LOCKED)
                UPDATE agent_runs SET status='running',lease=%s,attempts=attempts+1,
                expires=now()+make_interval(secs=>%s)
                WHERE tenant_id=%s AND id=(SELECT id FROM next)
                RETURNING id,session_id,book_id,prompt,mode,model_id,lease,checkpoint,compression_model_id""",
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
            self._owned(cur, run, "checkpoint=%s", Jsonb(checkpoint))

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
                """SELECT prompt,result->'decision'->>'summary' AS summary FROM agent_runs
                WHERE tenant_id=%s AND session_id=%s AND book_id=%s AND status='completed'
                ORDER BY ordinal""",
                (self.tenant, run.session_id, run.book_id),
            ).fetchall()
