"""PostgreSQL repository for tenant-scoped book and version metadata."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .files import StorageError, StoredObject, _validate_tenant_id, _validate_version

CONNECT_TIMEOUT = 4
DEFAULT_POOL_SIZE = 8
SCHEMA_PATH = Path(__file__).with_name("schema.sql")
VersionKind = Literal["original", "working", "export"]
VALID_VERSION_KINDS = {"original", "working", "export"}


class BookNotFoundError(StorageError):
    """Raised when a book does not exist in the caller's tenant scope."""


class VersionConflictError(StorageError):
    """Raised when an update targets a stale working version."""


@dataclass(frozen=True)
class BookRecord:
    tenant_id: str
    book_id: str
    title: str
    original_version: str
    current_version: str


@dataclass(frozen=True)
class BookVersionRecord:
    tenant_id: str
    book_id: str
    version: str
    parent_version: str | None
    kind: VersionKind
    object_key: str
    size_bytes: int


def load_schema_sql() -> str:
    return SCHEMA_PATH.read_text(encoding="utf-8")


def _row_to_book(row: dict) -> BookRecord:
    return BookRecord(
        tenant_id=row["tenant_id"],
        book_id=row["book_id"],
        title=row["title"],
        original_version=row["original_version"],
        current_version=row["current_version"],
    )


def _row_to_version(row: dict) -> BookVersionRecord:
    return BookVersionRecord(
        tenant_id=row["tenant_id"],
        book_id=row["book_id"],
        version=row["version"],
        parent_version=row["parent_version"],
        kind=row["kind"],
        object_key=row["object_key"],
        size_bytes=row["size_bytes"],
    )


class PostgresBookRepository:
    """Stores book ownership and version lineage with tenant RLS context."""

    def __init__(
        self, database_url: str, *, pool_size: int = DEFAULT_POOL_SIZE
    ) -> None:
        if not database_url:
            raise StorageError("未配置数据库连接地址")
        self.database_url = database_url
        options = psycopg.conninfo.conninfo_to_dict(database_url)
        self.pool = ConnectionPool(
            database_url,
            kwargs={
                "row_factory": dict_row,
                "connect_timeout": options.get("connect_timeout", CONNECT_TIMEOUT),
            },
            min_size=0,
            max_size=pool_size,
            timeout=10,
            check=ConnectionPool.check_connection,
            open=False,
        )

    def close(self):
        self.pool.close()

    def check_role(self):
        self.pool.open()
        with self.pool.connection() as conn:
            role = conn.execute(
                "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user"
            ).fetchone()
            if not role or role["rolsuper"] or role["rolbypassrls"]:
                raise StorageError("应用数据库角色不得具有 SUPERUSER 或 BYPASSRLS 权限")

    def init_schema(self) -> None:
        sql = load_schema_sql()
        with psycopg.connect(self.database_url) as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
            conn.commit()

    @contextmanager
    def _tenant_cursor(self, tenant_id: str) -> Iterator[psycopg.Cursor]:
        _validate_tenant_id(tenant_id)
        self.pool.open()
        with (
            self.pool.connection() as conn,
            conn.cursor() as cur,
        ):
            # Transaction-local setting consumed by PostgreSQL RLS policies.
            cur.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
            yield cur

    def register_original(
        self,
        tenant_id: str,
        book_id: str,
        title: str,
        stored: StoredObject,
        author: str | None = None,
        language: str | None = None,
    ) -> BookRecord:
        if stored.tenant_id != tenant_id:
            raise StorageError("文件对象与租户不匹配")
        _validate_version(stored.version)

        with self._tenant_cursor(tenant_id) as cur:
            cur.execute(
                """
                INSERT INTO books (
                    tenant_id, book_id, title, original_version, current_version,author,language
                )
                VALUES (%s, %s, %s, %s, %s,%s,%s)
                ON CONFLICT (tenant_id, original_version) DO NOTHING
                """,
                (
                    tenant_id,
                    book_id,
                    title[:256],
                    stored.version,
                    stored.version,
                    author,
                    language,
                ),
            )
            cur.execute(
                """
                SELECT tenant_id, book_id, title, original_version, current_version
                FROM books
                WHERE tenant_id = %s AND original_version = %s
                """,
                (tenant_id, stored.version),
            )
            row = cur.fetchone()
            if row is None:
                raise StorageError("登记原书失败")
            book = _row_to_book(row)
            cur.execute(
                """
                INSERT INTO book_versions (
                    tenant_id, book_id, version, parent_version,
                    kind, object_key, size_bytes, manifest
                )
                VALUES (%s, %s, %s, NULL, 'original', %s, %s, %s)
                ON CONFLICT (tenant_id, book_id, version) DO NOTHING
                """,
                (
                    tenant_id,
                    book.book_id,
                    stored.version,
                    stored.object_key,
                    stored.size_bytes,
                    Jsonb(stored.manifest) if stored.manifest is not None else None,
                ),
            )
            return book

    def get_book(self, tenant_id: str, book_id: str) -> BookRecord:
        with self._tenant_cursor(tenant_id) as cur:
            cur.execute(
                """
                SELECT tenant_id, book_id, title, original_version, current_version
                FROM books
                WHERE tenant_id = %s AND book_id = %s
                """,
                (tenant_id, book_id),
            )
            row = cur.fetchone()
            if row is None:
                raise BookNotFoundError("未找到指定书籍")
            return _row_to_book(row)

    def get_object(self, tenant_id: str, book_id: str, version: str) -> StoredObject:
        with self._tenant_cursor(tenant_id) as cur:
            cur.execute(
                """SELECT object_key,size_bytes,manifest FROM book_versions
            WHERE tenant_id=%s AND book_id=%s AND version=%s""",
                (tenant_id, book_id, version),
            )
            row = cur.fetchone()
            if not row:
                raise BookNotFoundError("未找到指定书籍版本")
            return StoredObject(
                tenant_id,
                version,
                row["size_bytes"],
                row["object_key"],
                row["manifest"],
            )

    def list_versions(self, tenant_id: str, book_id: str) -> list[BookVersionRecord]:
        with self._tenant_cursor(tenant_id) as cur:
            cur.execute(
                """
                SELECT tenant_id, book_id, version, parent_version,
                       kind, object_key, size_bytes
                FROM book_versions
                WHERE tenant_id = %s AND book_id = %s
                ORDER BY created_at ASC
                """,
                (tenant_id, book_id),
            )
            return [_row_to_version(row) for row in cur.fetchall()]

    def record_working_version(
        self,
        tenant_id: str,
        book_id: str,
        expected_version: str,
        stored: StoredObject,
        kind: VersionKind = "working",
        *,
        on_publish=None,
    ) -> BookVersionRecord:
        if stored.tenant_id != tenant_id:
            raise StorageError("文件对象与租户不匹配")
        if kind not in VALID_VERSION_KINDS or kind == "original":
            raise StorageError("无效的工作版本类型")
        _validate_version(expected_version)
        _validate_version(stored.version)

        with self._tenant_cursor(tenant_id) as cur:
            cur.execute(
                """
                UPDATE books
                SET current_version = %s, updated_at = now()
                WHERE tenant_id = %s AND book_id = %s AND current_version = %s
                RETURNING book_id
                """,
                (stored.version, tenant_id, book_id, expected_version),
            )
            if cur.fetchone() is None:
                cur.execute(
                    "SELECT 1 FROM books WHERE tenant_id = %s AND book_id = %s",
                    (tenant_id, book_id),
                )
                if cur.fetchone() is None:
                    raise BookNotFoundError("未找到指定书籍")
                raise VersionConflictError("书籍版本已变化，请重新读取后再提交修改")

            cur.execute(
                """
                INSERT INTO book_versions (
                    tenant_id, book_id, version, parent_version,
                    kind, object_key, size_bytes, manifest
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, book_id, version) DO NOTHING
                """,
                (
                    tenant_id,
                    book_id,
                    stored.version,
                    expected_version,
                    kind,
                    stored.object_key,
                    stored.size_bytes,
                    Jsonb(stored.manifest) if stored.manifest is not None else None,
                ),
            )
            if on_publish is not None:
                on_publish(cur, stored.version)
            return BookVersionRecord(
                tenant_id=tenant_id,
                book_id=book_id,
                version=stored.version,
                parent_version=expected_version,
                kind=kind,
                object_key=stored.object_key,
                size_bytes=stored.size_bytes,
            )
