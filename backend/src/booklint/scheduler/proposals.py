"""One durable working snapshot per book. Only the parent can advance it."""

from dataclasses import asdict, dataclass, replace
from threading import RLock

from ..storage import StoredObject, VersionConflictError
from ..storage.cas import ObjectStore
from ..tools.anchors import AgentInputError, Resolver, SourceQuote, TextQuote
from ..tools.revisions import Batch, BookContext, Edit, SourceEdit, preview_batch
from ..workspace import LoadedBook
from .inbox import pending
from .ledger import failure


@dataclass(frozen=True)
class FrozenBook(BookContext):
    view: LoadedBook
    revision: int = 0

    def load(self, version=None):
        if version and version != self.view.version:
            raise ValueError("只允许访问委派快照")
        return self.view


@dataclass(frozen=True)
class DraftBook(BookContext):
    draft: "Draft"

    def load(self, version=None):
        if version and version == self.draft.base.version:
            return self.draft.base
        if version and version != self.draft.live.version:
            return super().load(version)
        return self.draft.live


def proposal_diff(key, proposal):
    return dict(
        proposal_id=key,
        book_id=proposal["book_id"],
        base=proposal["batch"]["expected_version"],
        items=[
            dict(id=i, change=change)
            for i, change in enumerate(proposal["batch"]["changes"], 1)
            if i not in proposal.get("applied", [])
        ],
    )


def select_changes(batch, ids, base, live):
    resolver = Resolver(live.snapshot)
    before = Resolver(base.snapshot)
    changes = []
    for index in ids:
        change = batch.changes[index - 1]
        if base.version != live.version:
            if isinstance(change, (Edit, SourceEdit)):
                if isinstance(change, Edit):
                    chapter = change.spine_index - 1
                    if (
                        before.chapters[chapter]["path"]
                        != resolver.chapters[chapter]["path"]
                    ):
                        raise AgentInputError(
                            "chapter_changed", "章节路径变化", "请重新检查章节", index
                        )
                    quote = TextQuote.model_validate(
                        change.model_dump(exclude={"start"})
                    )
                else:
                    quote = SourceQuote.model_validate(
                        change.model_dump(exclude={"column"})
                    )
                change = type(change).model_validate(resolver.resolve(quote, index))
            elif base.snapshot.files.get(change.path) != live.snapshot.files.get(
                change.path
            ):
                raise AgentInputError(
                    "file_changed", "文件发生变化", "请重新检查文件", index
                )
        changes.append(change)
    return Batch(expected_version=live.version, changes=changes)


class LegacyDraftError(RuntimeError):
    """Never silently lose an in-flight pre-snapshot journal on upgrade."""


class Draft:
    def __init__(self, ledger, book, current, data=None):
        self.ledger = ledger
        self.lock = RLock()
        self.base = current
        self.book = DraftBook(book.space, book.tenant, book.book_id, self)
        self.cas = ObjectStore(book.space.store.root, book.tenant)
        if data is None:
            data = ledger.read()
        record = data.get("drafts", {}).get(book.book_id)
        if not record and any(
            "batch" in r
            and r.get("book_id", next(iter(ledger.run.book_ids), None)) == book.book_id
            for r in data.get("draft", [])
        ):
            raise LegacyDraftError("旧版未发布草稿需要在原版本完成或取消")
        if record and record["base"] != current.version:
            raise VersionConflictError("工作副本基准已变化")
        self.live = self.restore(record["stored"]) if record else current
        self.revision = sum(
            item["book_id"] == book.book_id for item in data.get("draft", [])
        )
        self.versions = {current.version, self.live.version}
        self.versions.update(
            r["version"]
            for r in data.get("draft", [])
            if r.get("book_id") == book.book_id
        )

    def restore(self, reference):
        if reference["version"] == self.base.version:
            return self.base
        stored = StoredObject(**reference)
        return replace(
            self.base,
            stored=stored,
            version=stored.version,
            snapshot=self.cas.load(stored),
        )

    def frozen(self, data, version):
        if version == self.base.version:
            return self.base
        return self.restore(data["frozen"][self.book.book_id][version])

    @property
    def changed(self):
        return self.live.snapshot.files != self.base.snapshot.files

    def apply(self, op, key, seen, items):
        with self.lock:
            data = self.ledger.read()
            if op in data.get("ops", {}):
                return data["ops"][op]
            proposal = data.get("proposals", {}).get(key)
            if not proposal or proposal["book_id"] != self.book.book_id:
                return failure("unknown_proposal")
            batch = Batch.model_validate(proposal["batch"])
            remaining = set(range(1, len(batch.changes) + 1)) - set(
                proposal.get("applied", [])
            )
            ids = sorted(remaining) if items == "all" else items
            if not ids or len(set(ids)) != len(ids) or not set(ids) <= remaining:
                return failure("invalid_selection")
            try:
                base = self.frozen(data, batch.expected_version)
                selected = select_changes(batch, ids, base, self.live)
                preview = preview_batch(self.live, selected)
            except AgentInputError as exc:
                return failure(
                    exc.code,
                    item=exc.index,
                    details=exc.details,
                    next_step=exc.next_step,
                )
            except (ValueError, KeyError, IndexError):
                return failure("conflict", items=ids, current=self.live.version)
            return self.write(op, seen, preview, key, ids)

    def write(self, op, seen, preview, proposal=None, items=None):
        with self.lock:
            if self.ledger.run.mode != "repair":
                return failure("report_only")
            if preview.batch.expected_version != self.live.version:
                return failure("stale_version")
            revision = preview.candidate.revision
            stored = (
                self.base.stored
                if revision.snapshot.files == self.base.snapshot.files
                else self.cas.persist(revision.snapshot)
            )
            book_id = self.book.book_id
            frame = self.restore(asdict(stored))
            with self.ledger.change(check_book=book_id) as (data, parent):
                if op in data["ops"]:
                    return data["ops"][op]
                drafts = data.setdefault("drafts", {})
                previous = (
                    drafts.get(book_id, {})
                    .get("stored", {})
                    .get("version", self.base.version)
                )
                if (
                    previous != self.live.version
                    or parent["library_version"] != self.base.version
                    or len(parent["instructions"]) != seen
                    or parent["publishing"]
                ):
                    return failure("stale_decision")
                if pending(parent["questions"]) or parent["access_request"]:
                    return failure("question_pending")
                if proposal:
                    data["proposals"][proposal].setdefault("applied", []).extend(items)
                drafts[book_id] = dict(base=self.base.version, stored=asdict(stored))
                data["draft"].append(
                    dict(
                        book_id=book_id,
                        proposal_id=proposal,
                        seen=seen,
                        version=frame.version,
                        paths=list(revision.paths),
                    )
                )
                reply = dict(
                    ok=True,
                    book_id=book_id,
                    version=frame.version,
                    paths=list(revision.paths),
                )
                if proposal:
                    reply.update(proposal_id=proposal, applied=items)
                data["ops"][op] = reply
            self.revision += 1
            self.live = frame
            self.versions.add(frame.version)
            return reply

    def publish(self, state, outcome, complete):
        live = self.live
        base = self.base
        if state.mode != "repair":
            raise ValueError("未经授权")
        space = self.book.space
        tenant = self.book.tenant
        paths = sorted(
            p
            for p in base.snapshot.files.keys() | live.snapshot.files.keys()
            if base.snapshot.files.get(p) != live.snapshot.files.get(p)
        )
        counts = space.validate_publication(tenant, base, live.snapshot.pack())
        stored = live.stored
        outcome.paths = paths
        space.repository.record_working_version(
            tenant,
            self.book.book_id,
            base.version,
            stored,
            kind="working",
            on_publish=lambda cur, version: complete(cur, version, counts),
        )
