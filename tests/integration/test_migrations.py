"""Migration round trip against a throwaway Postgres database.

Creates ``ddi_ai_test_<random>``, runs ``upgrade head`` -> ``downgrade base`` ->
``upgrade head`` and drops the database afterwards. The real ``ddi_ai`` database
is never touched. Skips if Postgres is unreachable.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url

from ddi_ai.config.settings import get_settings

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]
EXPECTED_TABLES = {
    "courses", "voice_profiles", "generation_runs", "documents", "users", "voice_verification_challenges",
}


def _plain(url) -> str:
    """Render a SQLAlchemy URL as a libpq DSN psycopg understands."""
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


@pytest.fixture(scope="module")
def test_db_url():
    base = make_url(get_settings().database_url)
    admin_dsn = _plain(base)
    try:
        admin = psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5)
    except psycopg.OperationalError as exc:
        pytest.skip(f"Postgres not reachable at {base.host}:{base.port} ({type(exc).__name__})")

    name = f"ddi_ai_test_{uuid.uuid4().hex[:12]}"
    with admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            yield _plain(base.set(database=name))
        finally:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _alembic_config(url: str) -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    cfg.attributes["url"] = url
    cfg.attributes["configure_logger"] = False  # don't let fileConfig reset pytest logging
    return cfg


def _connect(url: str):
    return psycopg.connect(url, connect_timeout=5)


def _tables(conn) -> set[str]:
    rows = conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
    ).fetchall()
    return {r[0] for r in rows}


def _vector_type(conn, table: str, column: str) -> str:
    row = conn.execute(
        "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
        "WHERE a.attrelid = %s::regclass AND a.attname = %s",
        (table, column),
    ).fetchone()
    return row[0]


def test_upgrade_downgrade_round_trip(test_db_url):
    cfg = _alembic_config(test_db_url)

    command.upgrade(cfg, "head")
    with _connect(test_db_url) as conn:
        tables = _tables(conn)
        assert EXPECTED_TABLES | {"alembic_version"} <= tables

        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0004",)

        # 0002: generation_runs.logs JSONB NOT NULL DEFAULT '[]'
        logs_col = conn.execute(
            "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = 'generation_runs' AND column_name = 'logs'"
        ).fetchone()
        assert logs_col is not None
        assert logs_col[0] == "jsonb"
        assert logs_col[1] == "NO"
        assert "'[]'::jsonb" in logs_col[2]

        indexdef = conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_documents_embedding_hnsw'"
        ).fetchone()
        assert indexdef is not None
        assert "USING hnsw" in indexdef[0]
        assert "vector_cosine_ops" in indexdef[0]

        assert _vector_type(conn, "documents", "embedding") == "vector(1536)"
        assert _vector_type(conn, "voice_profiles", "embedding") == "vector(256)"

        # Server defaults work: gen_random_uuid() and CHECK constraints.
        course_id = conn.execute(
            "INSERT INTO courses (slug, title, program_name) "
            "VALUES ('docker-101', 'Docker 101', 'Docker') RETURNING id, status"
        ).fetchone()
        assert course_id[1] == "draft"
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE courses SET status = 'bogus'")
        conn.rollback()

    command.downgrade(cfg, "0001")
    with _connect(test_db_url) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0001",)
        assert conn.execute(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'generation_runs' AND column_name = 'logs'"
        ).fetchone() is None

    command.downgrade(cfg, "base")
    with _connect(test_db_url) as conn:
        assert not (EXPECTED_TABLES & _tables(conn))
        # Extension is intentionally left in place.
        assert conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'").fetchone()

    command.upgrade(cfg, "head")
    with _connect(test_db_url) as conn:
        assert EXPECTED_TABLES <= _tables(conn)
