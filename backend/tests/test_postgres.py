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
