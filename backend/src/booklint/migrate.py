"""Run schema migrations and grant access to the restricted application role."""

import os
from pathlib import Path

import psycopg
from psycopg import sql

from .storage.postgres import load_schema_sql


def migrate_schema(conn: psycopg.Connection):
    conn.execute("SELECT pg_advisory_xact_lock(728819)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS booklint_migrations (version int PRIMARY KEY)"
    )
    if not conn.execute("SELECT 1 FROM booklint_migrations WHERE version=1").fetchone():
        conn.execute(load_schema_sql())
        conn.execute("INSERT INTO booklint_migrations VALUES (1)")
    if not conn.execute("SELECT 1 FROM booklint_migrations WHERE version=2").fetchone():
        conn.execute(
            "ALTER TABLE book_versions ADD COLUMN IF NOT EXISTS manifest JSONB"
        )
        conn.execute("INSERT INTO booklint_migrations VALUES (2)")

    if not conn.execute("SELECT 1 FROM booklint_migrations WHERE version=3").fetchone():
        conn.execute(
            Path(__file__)
            .with_name("storage")
            .joinpath("sessions.sql")
            .read_text(encoding="utf8")
        )
        conn.execute("INSERT INTO booklint_migrations VALUES (3)")

    if not conn.execute("SELECT 1 FROM booklint_migrations WHERE version=4").fetchone():
        conn.execute(
            Path(__file__)
            .with_name("storage")
            .joinpath("context.sql")
            .read_text(encoding="utf8")
        )
        conn.execute("INSERT INTO booklint_migrations VALUES (4)")

    if not conn.execute("SELECT 1 FROM booklint_migrations WHERE version=5").fetchone():
        conn.execute(
            Path(__file__)
            .with_name("storage")
            .joinpath("interaction.sql")
            .read_text(encoding="utf8")
        )
        conn.execute("INSERT INTO booklint_migrations VALUES (5)")

    if not conn.execute("SELECT 1 FROM booklint_migrations WHERE version=6").fetchone():
        conn.execute(
            Path(__file__)
            .with_name("storage")
            .joinpath("delegation.sql")
            .read_text(encoding="utf8")
        )
        conn.execute("INSERT INTO booklint_migrations VALUES (6)")

    if not conn.execute("SELECT 1 FROM booklint_migrations WHERE version=7").fetchone():
        conn.execute(
            Path(__file__)
            .with_name("storage")
            .joinpath("scope.sql")
            .read_text(encoding="utf8")
        )
        conn.execute("INSERT INTO booklint_migrations VALUES (7)")

    if not conn.execute("SELECT 1 FROM booklint_migrations WHERE version=8").fetchone():
        conn.execute(
            "ALTER TABLE agent_sessions ADD COLUMN pinned boolean NOT NULL DEFAULT false"
        )
        conn.execute(
            "ALTER TABLE agent_runs ADD COLUMN preferences text NOT NULL DEFAULT ''"
        )
        conn.execute("INSERT INTO booklint_migrations VALUES (8)")

    if not conn.execute("SELECT 1 FROM booklint_migrations WHERE version=9").fetchone():
        conn.execute(
            Path(__file__)
            .with_name("storage")
            .joinpath("usage.sql")
            .read_text(encoding="utf8")
        )
        conn.execute("INSERT INTO booklint_migrations VALUES (9)")

    # Version 7 already copied historical single-book references into both arrays.
    if not conn.execute(
        "SELECT 1 FROM booklint_migrations WHERE version=10"
    ).fetchone():
        conn.execute("ALTER TABLE agent_runs DROP COLUMN book_id")
        conn.execute("INSERT INTO booklint_migrations VALUES (10)")


def migrate():
    # Compose provisions the local login. External databases supply an existing role.
    password = os.getenv("BOOKLINT_BOOTSTRAP_PASSWORD")
    role = os.getenv("BOOKLINT_DB_USER", "booklint_app")
    url = os.getenv("MIGRATE_DATABASE_URL")
    if not url:
        raise ValueError("未配置 MIGRATE_DATABASE_URL")
    with psycopg.connect(url) as conn:
        migrate_schema(conn)
        if password:
            if role != "booklint_app":
                raise ValueError("仅允许自动配置本地 booklint_app 角色")
            if not conn.execute(
                "SELECT 1 FROM pg_roles WHERE rolname='booklint_app'"
            ).fetchone():
                conn.execute("CREATE ROLE booklint_app LOGIN")
            conn.execute(
                sql.SQL(
                    "ALTER ROLE booklint_app NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}"
                ).format(sql.Literal(password))
            )
        if not conn.execute(
            "SELECT 1 FROM pg_roles WHERE rolname=%s AND rolcanlogin AND NOT rolsuper AND NOT rolbypassrls",
            (role,),
        ).fetchone():
            raise ValueError("缺少可登录且受 RLS 限制的应用角色")
        for grant in (
            "GRANT SELECT, INSERT, UPDATE, DELETE ON agent_sessions,agent_runs,book_notes,note_operations,agent_events,agent_limits,child_checkpoints,agent_model_calls TO {}",
            "GRANT DELETE ON books TO {}",
            "GRANT USAGE ON SCHEMA public TO {}",
            "GRANT SELECT,INSERT ON books,book_versions TO {}",
            "GRANT UPDATE(current_version,updated_at) ON books TO {}",
        ):
            conn.execute(sql.SQL(grant).format(sql.Identifier(role)))


if __name__ == "__main__":
    migrate()
