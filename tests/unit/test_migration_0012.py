"""Migration 0012 and the branding and learning table definitions (luim design Data Models; Req 32.1, 32.6).

No database: the migration is rendered as offline SQL (Alembic ``as_sql``) and compared with the
DDL SQLAlchemy compiles from ``ddi_ai.db.tables``, so a column, CHECK, key or index that differs
between the two fails here. The round trip against PostgreSQL (Property 47) is
``tests/migrations/test_0012_roundtrip.py`` (task 5.8, ``integration``).
"""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path
from types import ModuleType

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from ddi_ai.db.tables import Base
from ddi_ai.security.egress import BRANDING_OVERRIDES, LEARNING_RECORDS, USER_BRAND_ASSETS

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATION = REPO_ROOT / "migrations" / "versions" / "20270115_0012_branding_and_learning.py"

BRANDING_TABLES = ("org_branding", "user_branding_override", "brand_assets")
LEARNING_TABLES = ("lesson_completions", "learning_events", "saved_courses", "learner_goals", "course_completions")
NEW_TABLES = BRANDING_TABLES + LEARNING_TABLES
SLUG_TABLES = ("lesson_completions", "learning_events", "saved_courses", "course_completions")


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_0012", MIGRATION)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _offline_sql(step: str) -> str:
    """The SQL ``upgrade()`` or ``downgrade()`` emits, rendered without a database."""
    module = _load_migration()
    buf = io.StringIO()
    ctx = MigrationContext.configure(dialect=postgresql.dialect(), opts={"as_sql": True, "output_buffer": buf})
    with Operations.context(ctx):
        getattr(module, step)()
    return buf.getvalue().replace("\t", "    ")


def _statements(sql: str) -> list[str]:
    return [" ".join(s.split()) for s in sql.split(";\n") if s.strip()]


def _table_elements(sql: str, table: str) -> set[str]:
    """Column and constraint lines of ``CREATE TABLE <table> (...)``."""
    start = sql.index(f"CREATE TABLE {table} (")
    end = sql.index("\n)", start)
    lines = sql[start:end].split("\n")[1:]
    return {" ".join(line.split()).rstrip(",").strip() for line in lines if line.strip()}


def _orm_table_sql(table: str) -> str:
    return str(CreateTable(Base.metadata.tables[table]).compile(dialect=postgresql.dialect())).replace("\t", "    ")


def _orm_index_sql(table: str) -> set[str]:
    return {
        " ".join(str(CreateIndex(index).compile(dialect=postgresql.dialect())).split())
        for index in Base.metadata.tables[table].indexes
    }


@pytest.fixture(scope="module")
def upgrade_sql() -> str:
    return _offline_sql("upgrade")


@pytest.fixture(scope="module")
def downgrade_sql() -> str:
    return _offline_sql("downgrade")


# ------------------------------------------------------------------ revision chain


def test_0012_is_the_single_head_after_0011() -> None:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["0012"]
    assert script.get_revision("0012").down_revision == "0011"


# ------------------------------------------------------------------ parity with ddi_ai.db.tables


@pytest.mark.parametrize("table", NEW_TABLES)
def test_create_table_matches_the_orm_definition(upgrade_sql: str, table: str) -> None:
    assert _table_elements(upgrade_sql, table) == _table_elements(_orm_table_sql(table), table)


@pytest.mark.parametrize("table", NEW_TABLES)
def test_indexes_match_the_orm_definition(upgrade_sql: str, table: str) -> None:
    created = {s for s in _statements(upgrade_sql) if s.startswith("CREATE INDEX ") and f" ON {table} (" in s}
    assert created == _orm_index_sql(table)


def test_generation_runs_snapshot_column_matches_the_orm(upgrade_sql: str) -> None:
    column = Base.metadata.tables["generation_runs"].c.render_branding_snapshot
    assert column.nullable and isinstance(column.type, postgresql.JSONB)
    assert "ALTER TABLE generation_runs ADD COLUMN render_branding_snapshot JSONB" in _statements(upgrade_sql)


# ------------------------------------------------------------------ Req 32.1, 32.2, 32.6: additive only


def test_upgrade_only_adds_and_seeds_the_empty_org_branding_row(upgrade_sql: str) -> None:
    allowed_creates = {f"CREATE TABLE {t} (" for t in NEW_TABLES}
    unexpected = []
    inserts = []
    for statement in _statements(upgrade_sql):
        if statement.startswith("CREATE TABLE "):
            ok = any(statement.startswith(prefix) for prefix in allowed_creates)
        elif statement.startswith("CREATE INDEX "):
            ok = any(f" ON {t} (" in statement for t in NEW_TABLES)
        elif statement.startswith("INSERT INTO "):
            inserts.append(statement)
            ok = True
        else:
            ok = statement == "ALTER TABLE generation_runs ADD COLUMN render_branding_snapshot JSONB"
        if not ok:
            unexpected.append(statement)
    assert not unexpected, unexpected
    # One Org_Branding row with no field set; nothing for existing users (Req 32.2, 32.6).
    assert inserts == [
        "INSERT INTO org_branding (id, \"values\", locked_fields, version) VALUES (1, '{}'::jsonb, '[]'::jsonb, 0)"
    ]


def test_downgrade_drops_only_what_upgrade_added(downgrade_sql: str) -> None:
    statements = _statements(downgrade_sql)
    assert statements[0] == "ALTER TABLE generation_runs DROP COLUMN render_branding_snapshot"
    dropped_tables = {s.removeprefix("DROP TABLE ") for s in statements if s.startswith("DROP TABLE ")}
    assert dropped_tables == set(NEW_TABLES)
    index_names = {
        s.split()[2] for t in NEW_TABLES for s in _orm_index_sql(t)
    }
    dropped_indexes = {s.removeprefix("DROP INDEX ") for s in statements if s.startswith("DROP INDEX ")}
    assert dropped_indexes == index_names
    others = [s for s in statements[1:] if not s.startswith(("DROP TABLE ", "DROP INDEX "))]
    assert not others, others


# ------------------------------------------------------------------ table rules


def test_learning_tables_cascade_from_users_and_check_the_slug() -> None:
    for name in LEARNING_TABLES:
        table = Base.metadata.tables[name]
        assert {(fk.parent.name, fk.column.table.name, fk.ondelete) for fk in table.foreign_keys} == {
            ("user_id", "users", "CASCADE")
        }, name
        assert table.c.user_id.primary_key or name == "learning_events", name
    for name in SLUG_TABLES:
        ddl = _orm_table_sql(name)
        assert f"CONSTRAINT ck_{name}_course_slug CHECK (course_slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$')" in ddl, ddl
    assert [c.name for c in Base.metadata.tables["lesson_completions"].primary_key] == [
        "user_id", "course_slug", "lesson_id"
    ]
    events = _orm_table_sql("learning_events")
    assert "id BIGINT GENERATED ALWAYS AS IDENTITY" in events
    assert "CHECK (kind IN ('lesson_completed', 'lab_passed', 'quiz_submitted'))" in events
    assert "CHECK (weekly_goal BETWEEN 1 AND 7)" in _orm_table_sql("learner_goals")


def test_new_pii_columns_are_marked() -> None:
    tables = Base.metadata.tables
    expected = {
        ("user_branding_override", "values"): BRANDING_OVERRIDES,
        ("brand_assets", "storage_key"): USER_BRAND_ASSETS,
        ("lesson_completions", "course_slug"): LEARNING_RECORDS,
        ("learning_events", "course_slug"): LEARNING_RECORDS,
        ("saved_courses", "course_slug"): LEARNING_RECORDS,
        ("learner_goals", "weekly_goal"): LEARNING_RECORDS,
        ("learner_goals", "milestone_text_ct"): LEARNING_RECORDS,
        ("course_completions", "course_slug"): LEARNING_RECORDS,
    }
    assert {key: tables[key[0]].c[key[1]].info.get("pii") for key in expected} == expected
    # Org_Branding is product copy, not personal data (design Part A).
    assert not any(c.info.get("pii") for c in tables["org_branding"].c)
