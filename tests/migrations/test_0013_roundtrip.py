"""Migration 0013 on PostgreSQL: the practice_exam_runs table (luim-advisor-and-course-creation task 5.5).

Reuses the throwaway ``db_at_0011`` database fixture and the connection helpers from the 0012
round-trip test. The real ``ddi_ai`` database is never touched, and everything skips when Postgres
is unreachable.

The test upgrades to ``0013`` (which applies ``0012`` first), downgrades to ``0012``, and upgrades
to ``0013`` again. After each step:

* the row counts of every table that existed at ``0011`` equal the counts recorded before the round
  trip;
* after an upgrade, ``practice_exam_runs`` exists with its columns, its two foreign keys and its two
  indexes;
* after the downgrade, ``practice_exam_runs`` no longer exists.

**Validates: Requirements 12.9, 12.10, 15.5**
"""

from __future__ import annotations

import uuid

import psycopg
import pytest
from alembic import command
from psycopg import sql

from tests.migrations.test_0012_roundtrip import (  # noqa: F401  (db_at_0011 is a pytest fixture)
    PREVIOUS,
    _alembic_config,
    _base_tables,
    _columns,
    _connect,
    _version,
    db_at_0011,
)

pytestmark = pytest.mark.integration

RUN_TABLE = "practice_exam_runs"
UPGRADED, DOWNGRADED = "0013", "0012"
RUN_COLUMNS = frozenset(
    {
        "id",
        "user_id",
        "course_slug",
        "question_ids",
        "kept_question_ids",
        "new_question_ids",
        "previous_run_id",
        "count",
        "pass_mark",
        "time_limit_minutes",
        "started_at",
        "deadline_at",
        "status",
        "submitted_at",
        "earned",
        "total",
        "passed",
    }
)
RUN_INDEXES = frozenset(
    {
        "ix_practice_exam_runs_user_id_course_slug_started_at",
        "ix_practice_exam_runs_previous_run_id",
    }
)
# (constraint name, local column, referenced table, ON DELETE action: "c" cascade, "n" set null)
RUN_FOREIGN_KEYS = frozenset(
    {
        ("fk_practice_exam_runs_user_id_users", "user_id", "users", "c"),
        ("fk_practice_exam_runs_previous_run_id_practice_exam_runs", "previous_run_id", RUN_TABLE, "n"),
    }
)


def _run_table_exists(conn: psycopg.Connection) -> bool:
    return conn.execute(f"SELECT to_regclass('public.{RUN_TABLE}') IS NOT NULL").fetchone()[0]


def _run_indexes(conn: psycopg.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND tablename = %s", (RUN_TABLE,)
    ).fetchall()
    return {row[0] for row in rows}


def _run_foreign_keys(conn: psycopg.Connection) -> set[tuple[str, str, str, str]]:
    rows = conn.execute(
        "SELECT c.conname, a.attname, rc.relname, c.confdeltype::text "
        "FROM pg_constraint c "
        "JOIN pg_class t ON t.oid = c.conrelid "
        "JOIN pg_class rc ON rc.oid = c.confrelid "
        "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] "
        "WHERE c.contype = 'f' AND t.relname = %s AND t.relnamespace = 'public'::regnamespace",
        (RUN_TABLE,),
    ).fetchall()
    return {(name, column, table, action) for name, column, table, action in rows}


def _row_counts(conn: psycopg.Connection, tables: set[str]) -> dict[str, int]:
    return {
        table: conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()[0]
        for table in sorted(tables)
    }


def _check_upgraded(url: str, existing: set[str], before: dict[str, int]) -> None:
    assert _version(url) == UPGRADED
    with _connect(url) as conn:
        assert _run_table_exists(conn), "practice_exam_runs must exist after the upgrade"
        assert _columns(conn, {RUN_TABLE})[RUN_TABLE] == RUN_COLUMNS
        assert _run_foreign_keys(conn) == RUN_FOREIGN_KEYS
        assert RUN_INDEXES <= _run_indexes(conn)
        assert _row_counts(conn, existing) == before


def _check_downgraded(url: str, existing: set[str], before: dict[str, int]) -> None:
    assert _version(url) == DOWNGRADED
    with _connect(url) as conn:
        assert not _run_table_exists(conn), "practice_exam_runs must be dropped by the downgrade"
        assert _row_counts(conn, existing) == before


def test_migration_0013_round_trip_creates_and_drops_practice_exam_runs(db_at_0011: str) -> None:
    """Upgrade to 0013, downgrade to 0012, upgrade to 0013 again. Existing tables keep their row counts."""
    url = db_at_0011
    assert _version(url) == PREVIOUS
    cfg = _alembic_config(url)

    with _connect(url) as conn:
        uid = uuid.uuid4()
        conn.execute(
            "INSERT INTO users (id, email_hmac, email_ct, password_hash) VALUES (%s, %s, %s, 'argon2-hash')",
            (uid, uuid.uuid4().hex + uuid.uuid4().hex, b"ct-" + uid.bytes),
        )
        existing = _base_tables(conn)
        before = _row_counts(conn, existing)
        assert not _run_table_exists(conn)

    command.upgrade(cfg, UPGRADED)  # applies 0012, then 0013
    _check_upgraded(url, existing, before)

    command.downgrade(cfg, DOWNGRADED)
    _check_downgraded(url, existing, before)

    command.upgrade(cfg, UPGRADED)
    _check_upgraded(url, existing, before)
