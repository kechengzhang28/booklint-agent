import os
from contextlib import contextmanager

import psycopg
import pytest

from booklint.storage import (
    BookNotFoundError,
    PostgresBookRepository,
    StorageError,
    StoredObject,
    VersionConflictError,
    load_schema_sql,
)

VERSION_A = "a" * 64
VERSION_B = "b" * 64


def test_schema_defines_tables_and_rls():
    sql = load_schema_sql()
    assert "CREATE TABLE IF NOT EXISTS books" in sql
    assert "CREATE TABLE IF NOT EXISTS book_versions" in sql
    assert "ENABLE ROW LEVEL SECURITY" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql
    assert "current_setting('app.tenant_id', true)" in sql


def test_repository_rejects_empty_dsn():
    with pytest.raises(StorageError):
        PostgresBookRepository("")


def test_repository_rejects_cross_tenant_object():
    repo = PostgresBookRepository("postgresql://example/booklint")
    other = StoredObject("tenant-b", VERSION_A, 10, "tenants/tenant-b/objects/aa/x")
    with pytest.raises(StorageError):
        repo.register_original("tenant-a", "book-1", "样书", other)
    with pytest.raises(StorageError):
        repo.record_working_version("tenant-a", "book-1", VERSION_A, other)


class _FakeCursor:
    def __init__(self, responses):
        self.responses = list(responses)
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append((sql.strip(), params))

    def fetchone(self):
        return self.responses.pop(0) if self.responses else None


def test_record_working_version_distinguishes_missing_and_conflict(monkeypatch):
    repo = PostgresBookRepository("postgresql://example/booklint")
    stored = StoredObject("tenant-a", VERSION_B, 42, "tenants/tenant-a/objects/bb/x")

    # Missing book -> BookNotFoundError
    missing_cursor = _FakeCursor([None, None])

    @contextmanager
    def fake_missing(_tenant_id):
        yield missing_cursor

    monkeypatch.setattr(repo, "_tenant_cursor", fake_missing)
    with pytest.raises(BookNotFoundError):
        repo.record_working_version("tenant-a", "book-1", VERSION_A, stored)

    # Existing book but stale version -> VersionConflictError
    conflict_cursor = _FakeCursor([None, {"?column?": 1}])

    @contextmanager
    def fake_conflict(_tenant_id):
        yield conflict_cursor

    monkeypatch.setattr(repo, "_tenant_cursor", fake_conflict)
    with pytest.raises(VersionConflictError):
        repo.record_working_version("tenant-a", "book-1", VERSION_A, stored)


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"),
    reason="Set TEST_DATABASE_URL to run live PostgreSQL integration test",
)
def test_live_postgres_roundtrip():
    repo = PostgresBookRepository(os.environ["TEST_DATABASE_URL"])
    repo.init_schema()
    orig = StoredObject(
        "tenant-a", VERSION_A, 10, f"tenants/tenant-a/objects/aa/{VERSION_A}.epub"
    )
    book = repo.register_original("tenant-a", "book-1", "样书", orig)
    assert book.current_version == VERSION_A
    with pytest.raises(BookNotFoundError):
        repo.get_book("tenant-b", "book-1")

    with psycopg.connect(repo.database_url) as conn:
        role = conn.execute(
            "SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user"
        ).fetchone()
        assert role == (False, False), "Use an isolated non-superuser test role"
        conn.execute("SET LOCAL app.tenant_id='tenant-b'")
        assert (
            conn.execute("SELECT 1 FROM books WHERE tenant_id='tenant-a'").fetchone()
            is None
        )
        assert (
            conn.execute(
                "SELECT 1 FROM book_versions WHERE tenant_id='tenant-a'"
            ).fetchone()
            is None
        )
        assert (
            conn.execute(
                "UPDATE books SET title='denied' WHERE tenant_id='tenant-a'"
            ).rowcount
            == 0
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO books SELECT 'tenant-a','denied','test',%s,%s",
                (VERSION_B, VERSION_B),
            )
        conn.rollback()
    assert repo.get_book("tenant-a", "book-1").title == "样书"


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"), reason="Requires isolated PostgreSQL"
)
def test_upgrade_v1_manifest(tmp_path):
    from uuid import uuid4

    from test_epub import sample

    from booklint.migrate import migrate_schema
    from booklint.patch import Patch
    from booklint.storage import FileStore
    from booklint.workspace import BookWorkspace

    dsn = os.environ["TEST_DATABASE_URL"]
    # A transaction-local schema isolates both tables and trigger functions.
    with psycopg.connect(dsn) as conn:
        conn.execute("CREATE SCHEMA test_upgrade_v1")
        conn.execute("SET LOCAL search_path=test_upgrade_v1")
        conn.execute(
            "CREATE TABLE books (tenant_id text, book_id text, PRIMARY KEY(tenant_id,book_id))"
        )
        conn.execute("CREATE TABLE book_versions (version char(64) PRIMARY KEY)")
        conn.execute("INSERT INTO book_versions VALUES (%s)", (VERSION_A,))
        conn.execute("CREATE TABLE booklint_migrations(version int PRIMARY KEY)")
        conn.execute("INSERT INTO booklint_migrations VALUES (1)")
        migrate_schema(conn)
        migrate_schema(conn)
        assert conn.execute("SELECT manifest FROM book_versions").fetchall() == [
            (None,)
        ]
        assert conn.execute("SELECT count(*) FROM booklint_migrations").fetchone() == (
            9,
        )
        conn.rollback()
    repo = PostgresBookRepository(dsn)
    repo.init_schema()
    store = FileStore(tmp_path)
    data = sample()
    tenant = uuid4().hex
    old = store.put(tenant, data)
    repo.register_original(tenant, "legacy", "legacy", old)
    workspace = BookWorkspace(store, repo)
    with pytest.raises(StorageError, match="清单"):
        workspace.load_book(tenant, "legacy")
    # A clean library has no previous registration of this archive digest.
    tenant = uuid4().hex
    workspace.import_book(tenant, data, book_id="current")
    patch = Patch(old.version, 1, 1, 2, "起", "落")
    saved = workspace.commit_batch(tenant, "current", old.version, [patch])[0]
    loaded = workspace.load_book(tenant, "current")
    assert loaded.stored.manifest and loaded.version == saved.version_record.version
    with pytest.raises(BookNotFoundError):
        repo.get_object("other", "current", loaded.version)
    workspace.restore(tenant, "current", loaded.version, old.version)
    assert (
        workspace.download_bytes(tenant, workspace.load_book(tenant, "current")) == data
    )


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"), reason="Requires isolated PostgreSQL"
)
def test_upgrade_keeps_manifest_and_cas_readable(tmp_path):
    from psycopg.types.json import Jsonb
    from test_epub import sample

    from booklint.epub.snapshot import encode
    from booklint.migrate import migrate_schema
    from booklint.storage import FileStore
    from booklint.storage.cas import ObjectStore

    raw = sample()
    store = FileStore(tmp_path)
    original = store.put("tenant", raw)
    objects = ObjectStore(store.root, "tenant")
    frame = objects.ingest(raw, original.version)
    with psycopg.connect(os.environ["TEST_DATABASE_URL"]) as conn:
        conn.execute("CREATE SCHEMA upgrade_manifest")
        conn.execute("SET LOCAL search_path=upgrade_manifest")
        conn.execute(load_schema_sql())
        conn.execute("CREATE TABLE booklint_migrations(version int PRIMARY KEY)")
        conn.execute("INSERT INTO booklint_migrations VALUES (1),(2)")
        conn.execute("SET LOCAL app.tenant_id='tenant'")
        conn.execute(
            "INSERT INTO books(tenant_id,book_id,title,original_version,current_version) VALUES ('tenant','book','test',%s,%s)",
            (frame.version, frame.version),
        )
        conn.execute(
            """INSERT INTO book_versions(tenant_id,book_id,version,kind,object_key,size_bytes,manifest)
            VALUES ('tenant','book',%s,'original',%s,%s,%s)""",
            (frame.version, original.object_key, len(raw), Jsonb(encode(frame.files))),
        )
        migrate_schema(conn)
        migrate_schema(conn)
        row = conn.execute("""SELECT b.tenant_id,b.current_version,v.size_bytes,v.object_key,v.manifest
            FROM books b JOIN book_versions v ON (b.tenant_id,b.book_id,b.current_version)=(v.tenant_id,v.book_id,v.version)""").fetchone()
        loaded = objects.load(StoredObject(*row))
        assert loaded.files == frame.files
        assert loaded.pack() == frame.pack()
        assert store.get("tenant", loaded.version) == raw
        conn.rollback()
