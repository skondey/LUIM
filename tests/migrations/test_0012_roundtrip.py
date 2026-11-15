"""Migration 0012 on PostgreSQL: Property 47 and the Req 32 data guarantees (luim task 5.8).

A module-scoped throwaway database ``ddi_ai_test_<random>`` is migrated to ``0011``; the real
``ddi_ai`` database is never touched, and everything skips when Postgres is unreachable.

* Property 47: each Hypothesis example inserts generated rows into pre-existing tables
  (``users``, ``user_preferences``, ``legal_acceptances``, ``courses``, ``generation_runs``),
  records the schema (columns, constraints, indexes, triggers) and every row of every
  pre-existing table, then runs upgrade ``0012`` -> downgrade ``0011`` -> upgrade ``0012`` ->
  downgrade ``0011``. After each step the pre-existing schema and rows equal the recorded
  state (the added ``generation_runs.render_branding_snapshot`` column aside, which is NULL on
  every existing run), and at ``0012`` the only branding or learning row is the seeded
  ``org_branding`` row: no override, asset or learning row exists for any existing user
  (Req 32.2, 32.3, 32.6). Rows accumulate across examples, so later examples upgrade over
  larger data sets.
* A failing step rolls back the whole revision (Req 32.7).
* The 0012 CHECKs and the CASCADE from ``users`` hold on the real tables (Req 32.1).

Connections are opened per step in autocommit mode, so no open transaction blocks the DDL.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from psycopg import sql
from psycopg.types.json import Jsonb
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from ddi_ai.config.settings import get_settings
from ddi_ai.db.tables import COURSE_STATUSES, PLAYBACK_SPEEDS, RUN_MODES, RUN_PHASES, RUN_STATUSES, USER_ROLES

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]
REVISION, PREVIOUS = "0012", "0011"
BRANDING_TABLES = frozenset({"org_branding", "user_branding_override", "brand_assets"})
LEARNING_TABLES = frozenset(
    {"lesson_completions", "learning_events", "saved_courses", "learner_goals", "course_completions"}
)
NEW_TABLES = BRANDING_TABLES | LEARNING_TABLES
ADDED_COLUMN = ("generation_runs", "render_branding_snapshot")


# --------------------------------------------------------------------------- #
# Database helpers
# --------------------------------------------------------------------------- #


def _plain(url: Any) -> str:
    """Render a SQLAlchemy URL as a libpq DSN psycopg understands."""
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


def _alembic_config(url: str) -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    cfg.attributes["url"] = url
    cfg.attributes["configure_logger"] = False  # don't let fileConfig reset pytest logging
    return cfg


@pytest.fixture(scope="module")
def db_at_0011() -> Iterator[str]:
    """A throwaway database at revision 0011, dropped after the module."""
    base = make_url(get_settings().database_url)
    try:
        admin = psycopg.connect(_plain(base), autocommit=True, connect_timeout=5)
    except psycopg.OperationalError as exc:
        pytest.skip(f"Postgres not reachable at {base.host}:{base.port} ({type(exc).__name__})")
    name = f"ddi_ai_test_{uuid.uuid4().hex[:12]}"
    with admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            url = _plain(base.set(database=name))
            command.upgrade(_alembic_config(url), PREVIOUS)
            yield url
        finally:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _connect(url: str) -> psycopg.Connection:
    return psycopg.connect(url, autocommit=True, connect_timeout=5)


def _version(url: str) -> str:
    with _connect(url) as conn:
        return conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]


def _at(url: str, revision: str) -> None:
    """Move the database to ``revision`` (a failed earlier example may have left it elsewhere)."""
    if _version(url) != revision:
        cfg = _alembic_config(url)
        if revision == PREVIOUS:
            command.downgrade(cfg, revision)
        else:
            command.upgrade(cfg, revision)


def _base_tables(conn: psycopg.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
    ).fetchall()
    return {r[0] for r in rows} - {"alembic_version"}


def _columns(conn: psycopg.Connection, tables: set[str]) -> dict[str, frozenset[str]]:
    rows = conn.execute(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = ANY(%s)",
        (sorted(tables),),
    ).fetchall()
    out: dict[str, set[str]] = {t: set() for t in tables}
    for table, column in rows:
        out[table].add(column)
    return {t: frozenset(c) for t, c in out.items()}


@dataclass(frozen=True)
class Schema:
    columns: tuple[tuple[Any, ...], ...]
    constraints: tuple[tuple[Any, ...], ...]
    indexes: tuple[tuple[Any, ...], ...]
    triggers: tuple[tuple[Any, ...], ...]

    def without_added_column(self) -> Schema:
        columns = tuple(c for c in self.columns if (c[0], c[1]) != ADDED_COLUMN)
        return Schema(columns, self.constraints, self.indexes, self.triggers)


def _schema(conn: psycopg.Connection, tables: set[str]) -> Schema:
    names = (sorted(tables),)
    columns = conn.execute(
        "SELECT table_name, column_name, ordinal_position, data_type, udt_name, is_nullable, column_default, "
        "character_maximum_length, numeric_precision, numeric_scale FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = ANY(%s) ORDER BY table_name, column_name",
        names,
    ).fetchall()
    constraints = conn.execute(
        "SELECT cl.relname, con.conname, con.contype, pg_get_constraintdef(con.oid) "
        "FROM pg_constraint con JOIN pg_class cl ON cl.oid = con.conrelid "
        "JOIN pg_namespace n ON n.oid = cl.relnamespace "
        "WHERE n.nspname = 'public' AND cl.relname = ANY(%s) ORDER BY 1, 2",
        names,
    ).fetchall()
    indexes = conn.execute(
        "SELECT tablename, indexname, indexdef FROM pg_indexes "
        "WHERE schemaname = 'public' AND tablename = ANY(%s) ORDER BY 1, 2",
        names,
    ).fetchall()
    triggers = conn.execute(
        "SELECT event_object_table, trigger_name, event_manipulation, action_timing, action_statement "
        "FROM information_schema.triggers WHERE event_object_schema = 'public' AND event_object_table = ANY(%s) "
        "ORDER BY 1, 2, 3",
        names,
    ).fetchall()
    return Schema(tuple(columns), tuple(constraints), tuple(indexes), tuple(triggers))


def _rows(conn: psycopg.Connection, columns: Mapping[str, frozenset[str]]) -> dict[str, list[str]]:
    """Every row of each table as canonical JSON of the given columns, sorted."""
    out: dict[str, list[str]] = {}
    for table in sorted(columns):
        keep = columns[table]
        query = sql.SQL("SELECT to_jsonb(t) FROM {} AS t").format(sql.Identifier(table))
        out[table] = sorted(
            json.dumps({k: v for k, v in row[0].items() if k in keep}, sort_keys=True, ensure_ascii=False)
            for row in conn.execute(query)
        )
    return out


def _check_new_data(conn: psycopg.Connection) -> None:
    """At 0012: the seeded Org_Branding row only; no row for any existing user (Req 32.2, 32.3, 32.6)."""
    assert conn.execute(
        'SELECT id, "values", locked_fields, version, updated_by, updated_at FROM org_branding'
    ).fetchall() == [(1, {}, [], 0, None, None)]
    for table in sorted(NEW_TABLES - {"org_branding"}):
        count = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()[0]
        assert count == 0, table
    assert conn.execute(
        "SELECT count(*) FROM generation_runs WHERE render_branding_snapshot IS NOT NULL"
    ).fetchone() == (0,)


# --------------------------------------------------------------------------- #
# Generated pre-existing rows
# --------------------------------------------------------------------------- #

# PostgreSQL text and JSONB reject NUL; surrogates are not valid UTF-8.
_TEXT = st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00")
texts = st.text(_TEXT, max_size=30)
names = st.text(_TEXT, min_size=1, max_size=40)
json_values = st.recursive(
    st.none() | st.booleans() | st.integers(-(2**31), 2**31) | texts,
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(_TEXT, max_size=8), inner, max_size=3),
    max_leaves=8,
)
json_objects = st.dictionaries(st.text(_TEXT, max_size=8), json_values, max_size=4)
VERIFIED_AT = datetime(2026, 1, 15, 8, 30, tzinfo=UTC)

users = st.fixed_dictionaries(
    {
        "role": st.sampled_from((*USER_ROLES, None)),
        "display_name_ct": st.none() | st.binary(min_size=1, max_size=32),
        "verified": st.booleans(),
        "mfa_enabled": st.booleans(),
        "is_active": st.booleans(),
        "playback_speed": st.none() | st.sampled_from(PLAYBACK_SPEEDS),
        "legal": st.lists(st.sampled_from(("terms", "privacy")), max_size=2, unique=True),
    }
)
courses = st.fixed_dictionaries(
    {"title": names, "program_name": names, "status": st.sampled_from(COURSE_STATUSES), "course_json": json_objects}
)
runs = st.fixed_dictionaries(
    {
        "course": st.none() | st.integers(0, 3),
        "program_name": names,
        "mode": st.sampled_from(RUN_MODES),
        "phase": st.sampled_from(RUN_PHASES),
        "status": st.sampled_from(RUN_STATUSES),
        "params": json_objects,
    }
)
existing_rows = st.fixed_dictionaries(
    {
        "users": st.lists(users, max_size=4),
        "courses": st.lists(courses, max_size=3),
        "runs": st.lists(runs, max_size=3),
    }
)


def _insert(url: str, rows: Mapping[str, Any]) -> None:
    """Insert ``rows`` in one transaction. Unique keys come from ``uuid4``, not from Hypothesis."""
    with psycopg.connect(url, connect_timeout=5) as conn:  # commits on a clean exit
        for user in rows["users"]:
            uid = uuid.uuid4()
            conn.execute(
                "INSERT INTO users (id, email_hmac, email_ct, display_name_ct, password_hash, role, "
                "email_verified_at, mfa_enabled, is_active) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    uid, uuid.uuid4().hex + uuid.uuid4().hex, b"ct-" + uid.bytes, user["display_name_ct"],
                    "argon2-hash", user["role"], VERIFIED_AT if user["verified"] else None,
                    user["mfa_enabled"], user["is_active"],
                ),
            )
            if user["playback_speed"] is not None:
                conn.execute(
                    "INSERT INTO user_preferences (user_id, playback_speed) VALUES (%s, %s)",
                    (uid, Decimal(user["playback_speed"])),
                )
            for doc_type in user["legal"]:
                conn.execute(
                    "INSERT INTO legal_acceptances (user_id, doc_type, version) VALUES (%s, %s, '2026-01')",
                    (uid, doc_type),
                )
        course_ids = [
            conn.execute(
                "INSERT INTO courses (slug, title, program_name, status, course_json) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (f"c-{uuid.uuid4().hex[:16]}", c["title"], c["program_name"], c["status"], Jsonb(c["course_json"])),
            ).fetchone()[0]
            for c in rows["courses"]
        ]
        for run in rows["runs"]:
            course_id = None
            if run["course"] is not None and course_ids:
                course_id = course_ids[run["course"] % len(course_ids)]
            conn.execute(
                "INSERT INTO generation_runs (course_id, program_name, mode, phase, status, params) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (course_id, run["program_name"], run["mode"], run["phase"], run["status"], Jsonb(run["params"])),
            )


# --------------------------------------------------------------------------- #
# Property 47
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 47: Migration round trip
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(rows=existing_rows)
def test_migration_0012_round_trip_keeps_existing_tables_and_rows(db_at_0011: str, rows: dict[str, Any]) -> None:
    """**Validates: Requirements 32.8** (and 32.2, 32.3, 32.6 at each upgrade)."""
    url = db_at_0011
    cfg = _alembic_config(url)
    _at(url, PREVIOUS)
    _insert(url, rows)

    with _connect(url) as conn:
        tables = _base_tables(conn)
        assert not tables & NEW_TABLES
        columns = _columns(conn, tables)
        schema = _schema(conn, tables)
        before = _rows(conn, columns)

    def check_upgraded() -> None:
        with _connect(url) as conn:
            assert _version(url) == REVISION
            assert _base_tables(conn) == tables | NEW_TABLES
            assert _schema(conn, tables).without_added_column() == schema
            assert _rows(conn, columns) == before  # same rows, same values, same counts
            _check_new_data(conn)

    def check_downgraded() -> None:
        with _connect(url) as conn:
            assert _version(url) == PREVIOUS
            assert _base_tables(conn) == tables
            assert _schema(conn, tables) == schema
            assert _rows(conn, columns) == before

    command.upgrade(cfg, REVISION)
    check_upgraded()
    command.downgrade(cfg, PREVIOUS)
    check_downgraded()
    command.upgrade(cfg, REVISION)
    check_upgraded()
    command.downgrade(cfg, PREVIOUS)  # the next example starts below 0012 again
    check_downgraded()


# --------------------------------------------------------------------------- #
# Examples
# --------------------------------------------------------------------------- #


def test_a_failing_step_rolls_back_the_whole_revision(db_at_0011: str) -> None:
    """Req 32.7: one transaction; the error names the failing operation; nothing stays applied."""
    url = db_at_0011
    _at(url, PREVIOUS)
    with _connect(url) as conn:
        # A table the revision creates late (after org_branding and its seed row) already exists.
        conn.execute("CREATE TABLE course_completions (blocker integer)")
    try:
        with pytest.raises(DBAPIError, match="course_completions"):
            command.upgrade(_alembic_config(url), REVISION)
        with _connect(url) as conn:
            assert _version(url) == PREVIOUS
            assert not (_base_tables(conn) & (NEW_TABLES - {"course_completions"}))
            assert ADDED_COLUMN[1] not in _columns(conn, {"generation_runs"})["generation_runs"]
    finally:
        with _connect(url) as conn:
            conn.execute("DROP TABLE IF EXISTS course_completions")


def test_0012_constraints_and_account_cascade(db_at_0011: str) -> None:
    """Req 32.1: the slug and range CHECKs, the single Org row and CASCADE from ``users``."""
    url = db_at_0011
    _at(url, REVISION)
    try:
        with _connect(url) as conn:
            uid = conn.execute(
                "INSERT INTO users (email_hmac, email_ct, password_hash) VALUES (%s, %s, 'x') RETURNING id",
                (uuid.uuid4().hex + uuid.uuid4().hex, b"ct"),
            ).fetchone()[0]
            rejected = (
                (psycopg.errors.CheckViolation, "INSERT INTO saved_courses (user_id, course_slug) VALUES (%s, 'Bad Slug')"),
                (
                    psycopg.errors.CheckViolation,
                    "INSERT INTO lesson_completions (user_id, course_slug, lesson_id) VALUES (%s, 'docker--x', 's01e01')",
                ),
                (psycopg.errors.CheckViolation, "INSERT INTO learner_goals (user_id, weekly_goal) VALUES (%s, 8)"),
                (
                    psycopg.errors.CheckViolation,
                    "INSERT INTO learning_events (user_id, kind, course_slug) VALUES (%s, 'video_watched', 'docker')",
                ),
            )
            for error, statement in rejected:
                with pytest.raises(error):
                    conn.execute(statement, (uid,))
            with pytest.raises(psycopg.errors.CheckViolation):
                conn.execute("INSERT INTO org_branding (id) VALUES (2)")

            conn.execute("INSERT INTO saved_courses (user_id, course_slug) VALUES (%s, 'docker')", (uid,))
            conn.execute(
                "INSERT INTO lesson_completions (user_id, course_slug, lesson_id) VALUES (%s, 'docker', 's01e01')",
                (uid,),
            )
            conn.execute(
                "INSERT INTO learning_events (user_id, kind, course_slug, lesson_id, season) "
                "VALUES (%s, 'lesson_completed', 'docker', 's01e01', 1)",
                (uid,),
            )
            conn.execute("INSERT INTO learner_goals (user_id, weekly_goal) VALUES (%s, 3)", (uid,))
            conn.execute(
                "INSERT INTO course_completions (user_id, course_slug, completed_on) VALUES (%s, 'docker', '2027-01-18')",
                (uid,),
            )
            conn.execute('INSERT INTO user_branding_override (user_id, "values") VALUES (%s, %s)', (uid, Jsonb({})))

            conn.execute("DELETE FROM users WHERE id = %s", (uid,))
            for table in sorted(NEW_TABLES - {"org_branding"}):
                count = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()[0]
                assert count == 0, table
    finally:
        _at(url, PREVIOUS)
