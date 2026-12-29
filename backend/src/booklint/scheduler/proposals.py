"""Rebuild a private draft from a versioned base and an ordered journal of validated batches."""

from dataclasses import dataclass, replace
from threading import RLock

from .. import validation
from ..epub.snapshot import Snapshot, packed, version_of
from ..storage import VersionConflictError
from ..storage.cas import ObjectStore
from ..tools.anchors import AgentInputError, Resolver, SourceQuote, TextQuote, locate
from ..tools.revisions import Batch, BookContext, Edit, SourceEdit
from ..workspace import Candidate, LoadedBook
from .inbox import pending
from .ledger import failure


@dataclass(frozen=True)
class FrozenBook(BookContext):
    view: LoadedBook

    def load(self, version=None):
        if version and version != self.view.version:
            raise ValueError("只允许访问委派快照")
        return self.view


@dataclass(frozen=True)
class DraftBook(BookContext):
    frames: list[LoadedBook]

    def load(self, version=None):
        if version and version != self.frames[-1].version:
            return super().load(version)
        if super().load().version != self.frames[0].version:
            raise VersionConflictError("书库版本变化，请重新检查")
        return self.frames[-1]


def advance(frame, batch, candidate=None):
    revision = Candidate.prepare(frame, batch.patches(), candidate).revision
    return replace(frame, data=revision.data, version=version_of(revision.data)), list(
        revision.paths
    )


def describe(proposal, offset=0, limit=20, status=None, items=None):
    rows = []
    groups = {}
    for n, change in enumerate(proposal["batch"]["changes"]):
        key = f"{n + 1:03d}"
        state = proposal["states"][n]
        signature = (
            (change.get("original"), change.get("replacement"))
            if "original" in change
            else (key,)
        )
        group = groups.setdefault(signature, "g" + key)
        if (status and status != state) or (
            items and key not in items and group not in items
        ):
            continue
        detail = (
            change
            if items
            else {k: v[:120] if isinstance(v, str) else v for k, v in change.items()}
        )
        rows.append(dict(id=key, group=group, status=state, change=detail))
    end = offset + limit
    return dict(
        ok=True,
        base=proposal["batch"]["expected_version"],
        total=len(rows),
        items=rows[offset:end],
        next=end if end < len(rows) else None,
    )


def choose(proposal, accept, reject, defer):
    entries = describe(proposal, limit=len(proposal["states"]))["items"]
    ids = {row["id"] for row in entries if row["status"] == "pending"}

    def expand(values):
        chosen = set()
        for value in values:
            matches = {
                r["id"]
                for r in entries
                if value in (r["id"], r["group"]) and r["id"] in ids
            }
            if not matches:
                raise ValueError
            chosen.update(matches)
        return chosen

    no = expand(reject)
    later = expand(defer)
    yes = ids - no - later if accept == "all" else expand(accept)
    if no & later or yes & (no | later) or not (no | later | yes):
        raise ValueError
    return yes, no


def expand_details(page, frame):
    resolver = Resolver(frame.data)
    for row in page["items"]:
        change = row["change"]
        if "original" not in change:
            continue
        schema = TextQuote if "spine_index" in change else SourceQuote
        _, text, key = resolver.scope(schema.model_validate(change), int(row["id"]) - 1)
        start = change[key]
        end = start + len(change["original"])
        row["context"] = {
            "before": text[max(0, start - 40) : start],
            "after": text[end : end + 40],
        }
    return page


def relocate(base, live, change, index):
    if base.version == live.version:
        return change
    if not isinstance(change, (Edit, SourceEdit)):
        if not isinstance(base.data, Snapshot) or base.data.files.get(
            change.path
        ) != live.data.files.get(change.path):
            raise ValueError("文件状态已变化")
        return change
    body = isinstance(change, Edit)
    quote = (TextQuote if body else SourceQuote).model_validate(change.model_dump())
    before, after = Resolver(base.data), Resolver(live.data)
    _, old, field = before.scope(quote, index)
    _, new, _ = after.scope(quote, index)
    if (
        body
        and before.chapters[change.spine_index - 1]["path"]
        != after.chapters[change.spine_index - 1]["path"]
    ):
        raise ValueError("章节路径变化")
    if old == new:
        return change
    pos = getattr(change, field)
    stop = pos + len(change.original)
    if new == old[:pos] + change.replacement + old[stop:]:
        return None
    offset = locate(new, quote.model_copy(update={field: None}), field, index)
    left = old[max(0, pos - 6) : pos]
    right = old[stop : stop + 6]
    if not new[:offset].endswith(left) or not new[
        offset + len(change.original) :
    ].startswith(right):
        raise ValueError("锚点上下文变化")
    return change.model_copy(update={field: offset})


def prepare(proposal, base, live, yes, no):
    changes = []
    index = 0
    try:
        batch = Batch.model_validate(proposal["batch"])
        for index, change in enumerate(batch.changes):
            key = f"{index + 1:03d}"
            if key in no:
                proposal["states"][index] = "rejected"
            if key in yes:
                item = relocate(base, live, change, index)
                proposal["states"][index] = "resolved" if item is None else "applied"
                if item is not None:
                    changes.append(item)
        if not changes:
            return None
        selected = Batch(expected_version=live.version, changes=changes)
        frame, paths = advance(live, selected)
        return frame, dict(
            batch=selected.model_dump(), paths=paths, version=frame.version
        )
    except (ValueError, AgentInputError, KeyError, IndexError) as exc:
        raise ProposalError(
            failure(
                getattr(exc, "code", "conflict"),
                item=f"{index + 1:03d}",
                base=base.version,
                current=live.version,
                details=getattr(exc, "details", {}),
            )
        ) from exc


class ProposalError(ValueError):
    def __init__(self, result):
        self.result = result


class Draft:
    def __init__(self, ledger, book, current):
        self.ledger = ledger
        self.lock = RLock()
        self.frames = [current]
        self.book = DraftBook(book.space, book.tenant, book.book_id, self.frames)
        for record in self.journal(ledger.read()):
            frame, _ = advance(self.frames[-1], Batch.model_validate(record["batch"]))
            if frame.version != record["version"]:
                raise VersionConflictError("工作副本不一致")
            self.frames.append(frame)

    def journal(self, data):
        return [
            r
            for r in data.get("draft", [])
            if r.get("book_id", self.ledger.run.book_id) == self.book.book_id
        ]

    def review(self, op, key, seen, accept, reject, defer):
        with self.lock:
            team = self.ledger.read()
            if op in team.get("ops", {}):
                return team["ops"][op]
            proposal = team.get("proposals", {}).get(key)
            if (
                not proposal
                or proposal.get("book_id", self.ledger.run.book_id) != self.book.book_id
            ):
                return failure("unknown_proposal")
            try:
                yes, no = choose(proposal, accept, reject, defer)
            except ValueError:
                return failure("invalid_selection")
            if yes and self.ledger.run.mode != "repair":
                return failure("report_only")
            live = self.book.load()
            try:
                result = prepare(
                    proposal, self.frames[proposal["frame"]], live, yes, no
                )
            except ProposalError as exc:
                return exc.result
            with self.ledger.change(check_book=self.book.book_id) as (latest, parent):
                if (
                    parent["library_version"] != self.frames[0].version
                    or len(self.journal(latest)) != len(self.frames) - 1
                    or len(parent["instructions"]) != seen
                ):
                    return failure("stale_decision")
                if yes and pending(parent["questions"]):
                    return failure("question_pending")
                if result:
                    frame, entry = result
                    latest["draft"].append(
                        dict(
                            entry, proposal_id=key, seen=seen, book_id=self.book.book_id
                        )
                    )
                latest["proposals"][key] = proposal
                counts = {
                    s: proposal["states"].count(s)
                    for s in ("pending", "applied", "resolved", "rejected")
                }
                reply = dict(
                    ok=True,
                    counts=counts,
                    book_id=self.book.book_id,
                    version=frame.version if result else live.version,
                )
                latest.setdefault("decisions", {})[op] = dict(
                    proposal_id=key,
                    book_id=self.book.book_id,
                    accepted=sorted(yes),
                    rejected=sorted(no),
                    deferred=defer,
                    seen=seen,
                    version=reply["version"],
                )
                latest["ops"][op] = reply
            if result:
                self.frames.append(frame)
            return reply

    def publish(self, state, outcome, complete):
        live = self.book.load()
        base = self.frames[0]
        journal = self.journal(self.ledger.read())
        superseded = any(entry["seen"] != state.context.seen for entry in journal)
        if outcome.decision.keep_draft is False or (
            superseded and outcome.decision.keep_draft is not True
        ):
            outcome.draft_discarded = True
            with self.ledger.store.cursor() as cur:
                complete(cur, None)
            return
        if outcome.decision.preview_id:
            live, _ = advance(
                live, state.proposals[outcome.decision.preview_id], state.candidate
            )
        if not state.checked or state.mode != "repair":
            raise ValueError("未经授权")
        if not isinstance(live.data, Snapshot):
            raise ValueError("需要清单快照")
        space = self.book.space
        tenant = self.book.tenant
        paths = sorted(
            p
            for p in base.data.files.keys() | live.data.files.keys()
            if base.data.files.get(p) != live.data.files.get(p)
        )
        if not paths:
            with self.ledger.store.cursor() as cur:
                complete(cur, None)
            return
        validation.validated(
            space.download_bytes(tenant, base), working_copy=packed(live.data)
        )
        stored = ObjectStore(space.store.root, tenant).persist(live.data)
        outcome.paths = paths
        space.repository.record_working_version(
            tenant,
            self.book.book_id,
            base.version,
            stored,
            kind="working",
            on_publish=complete,
        )
