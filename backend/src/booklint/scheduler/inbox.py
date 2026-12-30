"""Transactional inbox, question handoff and short-lived session event log."""

from uuid import uuid4

from psycopg.types.json import Jsonb


class PublishingError(LookupError):
    """Steering closed before this instruction arrived."""


class ReconsiderError(RuntimeError):
    """The model decision predates an instruction or an outstanding question."""


class SuspendedError(RuntimeError):
    """The worker released its lease while waiting for user input."""


def pending(questions):
    return [q for q in questions if "answer" not in q]


def locked(cur, tenant, key):
    row = cur.execute(
        """SELECT id,session_id,COALESCE(checkpoint ? 'publication',false) AS publishing,book_id,book_ids,access_request,grants,mode,status,started,reopen,prompt,questions,instructions,autonomy,ordinal
        FROM agent_runs WHERE tenant_id=%s AND id=%s FOR UPDATE""",
        (tenant, key),
    ).fetchone()
    if not row:
        raise LookupError
    return row


class Inbox:
    def __init__(self, store):
        self.store = store
        self.tenant = store.tenant

    def owned(self, cur, run):
        self.store._owned(cur, run, "lease=%s", run.lease)
        return locked(cur, self.tenant, run.id)

    def ask(self, run, operation, question, options, wait):
        with self.store.cursor() as cur:
            row = self.owned(cur, run)
            if row["autonomy"] == "automatic":
                raise LookupError
            questions = row["questions"]
            for q in questions:
                if q["operation"] == operation:
                    return q["id"]
            key = str(uuid4())
            questions.append(
                dict(
                    id=key,
                    operation=operation,
                    question=question,
                    options=options,
                    wait=wait,
                )
            )
            cur.execute(
                "UPDATE agent_runs SET questions=%s WHERE tenant_id=%s AND id=%s",
                (Jsonb(questions), self.tenant, run.id),
            )
            return key

    def send(self, key, message_id, text, question_id=None):
        with self.store.cursor() as cur:
            row = locked(cur, self.tenant, key)
            return self._append(
                cur,
                row,
                str(message_id),
                text,
                str(question_id) if question_id else None,
            )

    def _append(self, cur, row, key, text, question_id):
        messages = row["instructions"]
        for item in messages:
            if item["id"] == key:
                if item["text"] != text or item.get("question_id") != question_id:
                    raise LookupError
                return item
        if row["publishing"]:
            raise PublishingError
        if not row["started"] or row["status"] in ("cancelled", "completed"):
            raise LookupError
        message = dict(id=key, text=text, seq=len(messages) + 1)
        questions = row["questions"]
        if question_id:
            q = next((q for q in pending(questions) if q["id"] == question_id), None)
            if q is None:
                raise LookupError
            q["answer"] = text
            message.update(question_id=question_id, question=q["question"])
        messages.append(message)
        target = row["status"]
        if (
            target == "waiting"
            and question_id
            and not pending(questions)
            and not row["access_request"]
        ):
            target = "queued"
        cur.execute(
            """UPDATE agent_runs SET instructions=%s,questions=%s,status=%s
            WHERE tenant_id=%s AND id=%s""",
            (Jsonb(messages), Jsonb(questions), target, self.tenant, row["id"]),
        )
        return message

    def queue(self, key, text=None, target=None):
        with self.store.cursor() as cur:
            # Lock the earlier run first, matching the cancellation order.
            parent = locked(cur, self.tenant, target) if target else None
            row = locked(cur, self.tenant, key)
            if row["started"] or row["status"] != "queued":
                raise LookupError
            if parent:
                if (
                    parent["session_id"] != row["session_id"]
                    or parent["book_ids"] != row["book_ids"]
                    or parent["ordinal"] >= row["ordinal"]
                    or parent["mode"] != row["mode"]
                ):
                    raise LookupError
                self._append(cur, parent, str(key), row["prompt"], None)
            if text is None:
                cur.execute(
                    "UPDATE agent_runs SET status='cancelled' WHERE tenant_id=%s AND id=%s",
                    (self.tenant, key),
                )
            else:
                cur.execute(
                    "UPDATE agent_runs SET prompt=%s WHERE tenant_id=%s AND id=%s",
                    (text, self.tenant, key),
                )

    def before_model(self, run):
        with self.store.cursor() as cur:
            row = self.owned(cur, run)
            if (
                not row["access_request"]
                and row["book_ids"] == run.book_ids
                and not any(q["wait"] for q in pending(row["questions"]))
            ):
                return row["instructions"]
            self._park(
                cur,
                run,
                "waiting"
                if row["access_request"] or pending(row["questions"])
                else "queued",
                False,
            )
        raise SuspendedError

    def _park(self, cur, run, status, reopen):
        cur.execute(
            """UPDATE agent_runs SET status=%s,reopen=%s,lease=NULL,expires=NULL,attempts=0
            WHERE tenant_id=%s AND id=%s""",
            (status, reopen, self.tenant, run.id),
        )

    def after_graph(self, run, seen):
        with self.store.cursor() as cur:
            row = self.owned(cur, run)
            if row["access_request"] or pending(row["questions"]):
                self._park(cur, run, "waiting", True)
            elif len(row["instructions"]) != seen or row["book_ids"] != run.book_ids:
                self._park(cur, run, "queued", True)
            else:
                return
        raise SuspendedError

    def reconsider(self, run):
        with self.store.cursor() as cur:
            row = self.owned(cur, run)
            self._park(
                cur, run, "waiting" if pending(row["questions"]) else "queued", True
            )

    def begin_publication(self, run, seen, outcome):
        # Serialize the transition with steering before validating the first book.
        with self.store.cursor() as cur:
            self.guard(cur, run, seen)
            self.store._owned(
                cur,
                run,
                "checkpoint=COALESCE(checkpoint,'{}'::jsonb) || %s",
                Jsonb({"publication": outcome.model_dump(mode="json")}),
            )
            cur.execute(
                "SELECT agent_emit(%s,%s,%s,'status',%s)",
                (self.tenant, run.session_id, run.id, Jsonb({"publishing": True})),
            )

    def guard(self, cur, run, seen):
        row = self.owned(cur, run)
        if (
            row["access_request"]
            or row["book_ids"] != run.book_ids
            or pending(row["questions"])
            or seen != len(row["instructions"])
        ):
            raise ReconsiderError

    def emit(self, run, kind, payload):
        with self.store.cursor() as cur:
            self.store._owned(cur, run, "lease=%s", run.lease)
            cur.execute(
                "SELECT agent_emit(%s,%s,%s,%s,%s)",
                (self.tenant, run.session_id, run.id, kind, Jsonb(payload)),
            )

    def replay(self, session, after):
        with self.store.cursor() as cur:
            row = cur.execute(
                "SELECT event_cursor FROM agent_sessions WHERE tenant_id=%s AND id=%s",
                (self.tenant, session),
            ).fetchone()
            if not row:
                raise LookupError
            end = row["event_cursor"]
            events = cur.execute(
                """SELECT seq,run_id,kind,payload FROM agent_events
                WHERE tenant_id=%s AND session_id=%s AND seq>%s AND seq<=%s ORDER BY seq LIMIT 64""",
                (self.tenant, session, after, end),
            ).fetchall()
            if after > end or (
                after < end and (not events or events[0]["seq"] != after + 1)
            ):
                return [dict(seq=end, kind="reset", run_id=None, payload={})]
            return events
