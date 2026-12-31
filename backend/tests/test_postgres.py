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
            10,
        )
        fields = {
            c.name for c in conn.execute("SELECT * FROM agent_runs LIMIT 0").description
        }
        assert {"sent_books", "book_ids", "grants"} <= fields
        assert "book_id" not in fields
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


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"), reason="Requires isolated PostgreSQL"
)
@pytest.mark.parametrize("limit", [1, 3])
def test_pool_tenant_scope_after_commit_rollback_and_contention(limit):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from uuid import uuid4

    tenants = [uuid4().hex for _ in range(2)]
    key = uuid4().hex
    with closing(
        PostgresBookRepository(os.environ["TEST_DATABASE_URL"], pool_size=limit)
    ) as repo:
        repo.init_schema()
        repo.check_role()
        for tenant in tenants:
            repo.register_original(
                tenant,
                key,
                tenant,
                StoredObject(
                    tenant,
                    VERSION_A,
                    10,
                    f"tenants/{tenant}/objects/aa/{VERSION_A}.epub",
                ),
            )
        with (
            pytest.raises(psycopg.errors.DivisionByZero),
            repo._tenant_cursor(tenants[0]) as cur,
        ):
            cur.execute("UPDATE books SET title='rolled back' WHERE book_id=%s", (key,))
            cur.execute("SELECT 1 / 0")
        with repo.pool.connection() as conn:
            assert not conn.execute(
                "SELECT current_setting('app.tenant_id',true) AS id"
            ).fetchone()["id"]
            assert not conn.execute(
                "SELECT 1 FROM books WHERE book_id=%s", (key,)
            ).fetchall()

        def query(tenant):
            with repo._tenant_cursor(tenant) as cur:
                rows = cur.execute(
                    "SELECT title, pg_backend_pid() AS pid FROM books WHERE book_id=%s",
                    (key,),
                ).fetchall()
                assert [row["title"] for row in rows] == [tenant]
                return rows[0]["pid"]

        with ThreadPoolExecutor(max_workers=12) as workers:
            pids = set(workers.map(query, tenants * 60))
        assert 1 <= len(pids) <= limit
        assert repo.pool.get_stats()["pool_size"] <= limit
    assert repo.pool.closed


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"), reason="Requires isolated PostgreSQL"
)
def test_library_lifespan_without_agent_settings(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from booklint.app import app
    from booklint.migrate import migrate_schema

    url = os.environ["TEST_DATABASE_URL"]
    with psycopg.connect(url) as conn:
        migrate_schema(conn)
    monkeypatch.setenv("BOOKLINT_ROOT", str(tmp_path))
    monkeypatch.setenv("BOOKLINT_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("BOOKLINT_DB_POOL_SIZE", "1")
    with TestClient(app) as client:
        pool = app.state.workspace.repository.pool
        for _ in range(3):
            assert client.get("/api/books").status_code == 200
        assert pool.get_stats()["connections_num"] == 1
        assert not (tmp_path / ".booklint-db").exists()
    assert pool.closed


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"), reason="Requires isolated PostgreSQL"
)
def test_upgrade_v9_preserves_sent_and_granted_books():
    from booklint.migrate import migrate_schema

    with psycopg.connect(os.environ["TEST_DATABASE_URL"]) as conn:
        conn.execute("CREATE SCHEMA test_upgrade_v9")
        conn.execute("SET LOCAL search_path=test_upgrade_v9")
        conn.execute("CREATE TABLE booklint_migrations(version int PRIMARY KEY)")
        conn.execute("INSERT INTO booklint_migrations SELECT generate_series(1,9)")
        conn.execute("""CREATE TABLE agent_runs (
            book_id text, sent_books text[] NOT NULL,
            book_ids text[] NOT NULL, grants jsonb NOT NULL
        )""")
        conn.execute("""INSERT INTO agent_runs VALUES
            ('a','{a}','{a,b}','[{"book_ids":["b"]}]'),
            (NULL,'{}','{}','[]')""")
        before = conn.execute(
            "SELECT sent_books,book_ids,grants FROM agent_runs ORDER BY sent_books"
        ).fetchall()
        migrate_schema(conn)
        migrate_schema(conn)
        assert (
            conn.execute("SELECT * FROM agent_runs ORDER BY sent_books").fetchall()
            == before
        )
        conn.rollback()
