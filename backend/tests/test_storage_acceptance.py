"""Exercise publication boundaries in a disposable non-superuser database."""

import os
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from multiprocessing import get_context
from uuid import uuid4

import psycopg
import pytest
from disk_objectstore import Container
from test_epub import sample

from booklint.patch import Patch, apply_batch
from booklint.storage import FileStore, PostgresBookRepository, VersionConflictError
from booklint.workspace import BookWorkspace


@pytest.fixture
def stored(tmp_path):
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Requires isolated PostgreSQL")
    repo = PostgresBookRepository(dsn)
    repo.init_schema()
    space = BookWorkspace(FileStore(tmp_path), repo)
    tenant = uuid4().hex
    book = space.import_book(tenant, sample())
    yield space, tenant, book
    repo.close()


def replacement(base, text):
    return Patch(base, 1, 1, 2, "起", text)


def publish_in_worker(root, book, text, ready):
    class RacingRepository(PostgresBookRepository):
        def record_working_version(self, **kwargs):
            # Each process has now persisted its distinct CAS object.
            ready.wait(timeout=30)
            return super().record_working_version(**kwargs)

    repo = RacingRepository(os.environ["TEST_DATABASE_URL"])
    space = BookWorkspace(FileStore(root), repo)
    base = book.current_version
    try:
        saved = space.commit_batch(
            book.tenant_id, book.book_id, base, [replacement(base, text)]
        )[0]
    except VersionConflictError:
        return os.getpid(), None
    return os.getpid(), saved.version_record.version


def test_concurrent_publish_and_offline_orphans(stored, tmp_path):
    space, tenant, book = stored
    base = book.current_version
    ctx = get_context("spawn")
    with (
        ctx.Manager() as manager,
        ProcessPoolExecutor(max_workers=2, mp_context=ctx) as workers,
    ):
        ready = manager.Barrier(2)
        tasks = [
            workers.submit(publish_in_worker, tmp_path, book, text, ready)
            for text in ("落", "止")
        ]
        results = [task.result(timeout=60) for task in tasks]
    assert len({pid for pid, _ in results}) == 2
    versions = [version for _, version in results]
    assert versions.count(None) == 1
    winner = next(v for v in versions if v)
    assert space.load_book(tenant, book.book_id).version == winner
    assert len(space.list_versions(tenant, book.book_id)) == 2
    # Advance once more: a history-only object must survive offline reclamation.
    prior = space.load_book(tenant, book.book_id, winner)
    old = prior.snapshot.pack()
    new = space.commit_batch(
        tenant,
        book.book_id,
        winner,
        [Patch(winner, 1, 1, 2, "落" if versions[0] else "止", "静")],
    )[0]
    current = new.version_record.version
    other = space.import_book(tenant, sample(broken=True))
    snapshots = [
        space.load_book(tenant, item.book_id, v.version)
        for item in (book, other)
        for v in space.list_versions(tenant, item.book_id)
    ]
    assert {s.version for s in snapshots} == {
        base,
        winner,
        current,
        other.current_version,
    }
    reachable = {
        member.digest for s in snapshots for member in s.snapshot.files.values()
    }
    expected = {s.version: s.snapshot.pack() for s in snapshots}
    # Only this test owns the directory, and all writers/readers have stopped.
    cas = Container(tmp_path / "tenants" / tenant / "cas")
    try:
        unused = set(cas.list_all_objects()) - reachable
        assert len(unused) == 1
        losing_text = "落" if versions[0] is None else "止"
        candidate = apply_batch(
            space.load_book(tenant, book.book_id, base).snapshot,
            [replacement(base, losing_text)],
        )
        assert unused == {candidate.snapshot.files["O/a 1.xhtml"].digest}
        cas.delete_objects(list(unused))
        assert set(cas.list_all_objects()) == reachable
    finally:
        cas.close()
    for snapshot in snapshots:
        assert snapshot.snapshot.pack() == expected[snapshot.version]
    space.restore(tenant, book.book_id, current, winner)
    assert space.load_book(tenant, book.book_id).snapshot.pack() == old


def test_transaction_abort_after_publication_sql(stored, monkeypatch):
    space, tenant, book = stored
    repo = space.repository
    base = book.current_version
    cursor = repo._tenant_cursor
    publish = repo.record_working_version

    @contextmanager
    def abort(tenant_id):
        with cursor(tenant_id) as cur:
            yield cur
            # Both the pointer update and version insert are pending in PostgreSQL.
            assert (
                cur.execute(
                    "SELECT count(*) AS n FROM book_versions WHERE tenant_id=%s",
                    (tenant,),
                ).fetchone()["n"]
                == 2
            )
            cur.execute("SELECT 1/0")

    def fail(**kwargs):
        with monkeypatch.context() as local:
            local.setattr(repo, "_tenant_cursor", abort)
            return publish(**kwargs)

    patch = replacement(base, "落")
    with monkeypatch.context() as local:
        local.setattr(repo, "record_working_version", fail)
        with pytest.raises(psycopg.errors.DivisionByZero):
            space.commit_batch(tenant, book.book_id, base, [patch])
    reopened = BookWorkspace(space.store, PostgresBookRepository(repo.database_url))
    assert reopened.load_book(tenant, book.book_id).version == base
    assert len(reopened.list_versions(tenant, book.book_id)) == 1
    saved = reopened.commit_batch(tenant, book.book_id, base, [patch])[0]
    assert (
        reopened.load_book(tenant, book.book_id).version == saved.version_record.version
    )
    assert len(reopened.list_versions(tenant, book.book_id)) == 2


def test_partial_object_write_and_retry(stored, monkeypatch):
    space, tenant, book = stored
    base = book.current_version
    patches = [replacement(base, "落"), Patch(base, 2, 1, 0, "尾声", "终章")]
    original = Container.add_object
    calls = 0

    def interrupted(container, data):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected interruption")
        return original(container, data)

    with monkeypatch.context() as local:
        local.setattr(Container, "add_object", interrupted)
        with pytest.raises(OSError, match="injected interruption"):
            space.commit_batch(tenant, book.book_id, base, patches)
    assert calls == 2
    loaded = space.load_book(tenant, book.book_id)
    assert (
        loaded.version == base
        and sha256(space.download_bytes(tenant, loaded)).hexdigest() == base
    )
    assert len(space.list_versions(tenant, book.book_id)) == 1
    saved, revision = space.commit_batch(tenant, book.book_id, base, patches)
    loaded = space.load_book(tenant, book.book_id)
    assert loaded.version == saved.version_record.version
    assert loaded.snapshot.pack() == revision.snapshot.pack()
