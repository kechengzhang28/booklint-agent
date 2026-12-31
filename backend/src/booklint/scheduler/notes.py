"""One logical Markdown note per book, independent of EPUB revisions."""

from pydantic import BaseModel, ConfigDict, Field

from .sessions import Run, Sessions


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    original: str | None = Field(min_length=1)
    replacement: str


class ConflictError(ValueError):
    def __init__(self, code, index=None):
        self.code = code
        self.index = index


def apply_changes(text: str, changes: list[Change]) -> str:
    spans = []
    suffix = []
    for index, change in enumerate(changes):
        anchor = change.original
        if anchor is None:
            suffix.append(change.replacement)
            continue
        start = text.find(anchor)
        if start < 0:
            raise ConflictError("not_found", index)
        if text.find(anchor, start + 1) >= 0:
            raise ConflictError("ambiguous", index)
        end = start + len(anchor)
        if any(start < right and end > left for left, right, _ in spans):
            raise ConflictError("overlap", index)
        spans.append((start, end, change.replacement))
    for start, end, replacement in sorted(spans, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text + "".join(suffix)


class Notes:
    def __init__(self, store: Sessions, run: Run, book_id: str):
        self.store = store
        self.run = run
        if book_id not in run.book_ids:
            raise LookupError
        self.key = (store.tenant, book_id)

    def read(self):
        with self.store.cursor() as cur:
            return cur.execute(
                "SELECT content,revision FROM book_notes WHERE tenant_id=%s AND book_id=%s",
                self.key,
            ).fetchone() or {"content": "", "revision": 0}

    def update(
        self,
        operation: str,
        *,
        changes: list[Change] | None = None,
        expected_revision: int | None = None,
        content: str | None = None,
    ):
        op = (self.store.tenant, self.run.id, operation)
        with self.store.cursor() as cur:
            # Fence stale workers and serialize retries of the same graph step.
            self.store._owned(cur, self.run, "lease=%s", self.run.lease)
            previous = cur.execute(
                "SELECT revision FROM note_operations WHERE tenant_id=%s AND run_id=%s AND operation=%s",
                op,
            ).fetchone()
            if previous:
                return previous
            cur.execute(
                "INSERT INTO book_notes(tenant_id,book_id) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                self.key,
            )
            # Lock only for this short transaction. Revalidate every anchor on the latest text.
            row = cur.execute(
                "SELECT content,revision FROM book_notes WHERE tenant_id=%s AND book_id=%s FOR UPDATE",
                self.key,
            ).fetchone()
            try:
                if changes:
                    content = apply_changes(row["content"], changes)
                elif expected_revision != row["revision"] or content is None:
                    raise ConflictError("revision_conflict")
            except ConflictError as exc:
                return dict(
                    error=exc.code,
                    index=exc.index,
                    revision=row["revision"],
                    hint="read_notes 后合并并重试",
                )
            result = cur.execute(
                """UPDATE book_notes SET content=%s,revision=revision+1,updated_at=clock_timestamp()
                WHERE tenant_id=%s AND book_id=%s RETURNING revision""",
                (content, *self.key),
            ).fetchone()
            cur.execute(
                "INSERT INTO note_operations(tenant_id,run_id,operation,revision) VALUES(%s,%s,%s,%s)",
                (*op, result["revision"]),
            )
            return result
