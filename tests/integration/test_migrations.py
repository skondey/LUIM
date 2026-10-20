"""Migration round trip against a throwaway Postgres database.

Creates ``ddi_ai_test_<random>``, runs ``upgrade head`` -> ``downgrade base`` ->
``upgrade head`` and drops the database afterwards. The real ``ddi_ai`` database
is never touched. Skips if Postgres is unreachable.
"""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.engine import make_url

from ddi_ai.config.settings import get_settings
from ddi_ai.db.tables import AUDIT_GENESIS_HASH

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]
EXPECTED_TABLES = {
    "courses", "voice_profiles", "generation_runs", "documents", "users", "voice_verification_challenges",
    "audit_log", "audit_head", "audit_anchor",
    "purchases", "subscriptions", "entitlements", "credit_accounts", "credit_ledger", "webhook_events",
    "billing_review", "course_listings", "program_runs_billing", "cost_usage",
    "privacy_requests", "deletion_steps", "pseudonym_financial",
    "assistant_conversations", "assistant_messages", "support_requests", "admin_alerts", "cap_changes",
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

        head = ScriptDirectory.from_config(cfg).get_current_head()
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (head,)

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
        # 0010: ciphertext column added; on a fresh database nothing is encrypted yet,
        # so the plaintext column is kept.
        assert _vector_type(conn, "voice_profiles", "embedding") == "vector(256)"
        assert _vector_type(conn, "voice_profiles", "embedding_ct") == "bytea"
        # 0011: an empty users table has no row without email_ct, so plaintext email is dropped.
        assert conn.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_name = 'users' AND column_name = 'email'"
        ).fetchone() is None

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


def _append_audit(conn, seq: int, prev_hash: str, ts: str) -> str:
    """Append one entry the way ddi_ai.security.audit does: lock head, insert, advance head."""
    entry_hash = hashlib.sha256(f"{prev_hash}|{seq}".encode()).hexdigest()  # content hash is the app's job
    conn.execute("SELECT seq, hash FROM audit_head WHERE id = 1 FOR UPDATE")
    conn.execute(
        "INSERT INTO audit_log (seq, ts, actor_id, action, outcome, prev_hash, hash) "
        "VALUES (%s, %s, 'anonymous', 'sign_in', 'success', %s, %s)",
        (seq, ts, prev_hash, entry_hash),
    )
    conn.execute("UPDATE audit_head SET seq = %s, hash = %s WHERE id = 1", (seq, entry_hash))
    return entry_hash


def test_audit_log_is_append_only_and_purge_moves_anchor(test_db_url):
    """Migration 0006: genesis seed, guard triggers and audit_purge() (Req 20.2, 20.7, 22.3)."""
    command.upgrade(_alembic_config(test_db_url), "head")
    genesis = hashlib.sha256(b"ddi-ai-audit-genesis").hexdigest()
    assert genesis == AUDIT_GENESIS_HASH

    with _connect(test_db_url) as conn:
        assert conn.execute("SELECT seq, hash FROM audit_head").fetchall() == [(0, genesis)]
        assert conn.execute("SELECT seq, hash FROM audit_anchor").fetchall() == [(0, genesis)]

        h1 = _append_audit(conn, 1, genesis, "2020-01-01T00:00:00.123Z")
        h2 = _append_audit(conn, 2, h1, "2030-01-01T00:00:00Z")
        conn.commit()

        rejected = [
            (psycopg.errors.InsufficientPrivilege, "UPDATE audit_log SET action = 'x' WHERE seq = 1", ()),
            (psycopg.errors.InsufficientPrivilege, "DELETE FROM audit_log WHERE seq = 1", ()),
            (psycopg.errors.InsufficientPrivilege, "TRUNCATE audit_log", ()),
            (psycopg.errors.InsufficientPrivilege, "UPDATE audit_head SET seq = 5", ()),
            (psycopg.errors.InsufficientPrivilege, "DELETE FROM audit_anchor", ()),
            # Gap in the sequence and wrong prev_hash.
            (
                psycopg.errors.IntegrityConstraintViolation,
                "INSERT INTO audit_log (seq, ts, actor_id, action, outcome, prev_hash, hash) "
                "VALUES (4, now(), 'a', 'b', 'success', %s, %s)",
                (h2, h2),
            ),
            (
                psycopg.errors.IntegrityConstraintViolation,
                "INSERT INTO audit_log (seq, ts, actor_id, action, outcome, prev_hash, hash) "
                "VALUES (3, now(), 'a', 'b', 'success', %s, %s)",
                (genesis, h2),
            ),
        ]
        for error, sql, params in rejected:
            with pytest.raises(error):
                conn.execute(sql, params)
            conn.rollback()
        # The anchor moves only inside audit_purge().
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE audit_anchor SET seq = 1, hash = %s", (h1,))
        conn.rollback()

        assert conn.execute("SELECT seq FROM audit_log ORDER BY seq").fetchall() == [(1,), (2,)]

        # Only seq 1 is older than the cutoff; the anchor moves to it.
        assert conn.execute("SELECT audit_purge('2025-01-01T00:00:00Z')").fetchone() == (1,)
        conn.commit()
        assert conn.execute("SELECT seq FROM audit_log ORDER BY seq").fetchall() == [(2,)]
        assert conn.execute("SELECT seq, hash FROM audit_anchor").fetchone() == (1, h1)
        assert conn.execute("SELECT current_setting('ddi.audit_purge', true)").fetchone()[0] in ("off", "", None)
        assert conn.execute("SELECT audit_purge('2025-01-01T00:00:00Z')").fetchone() == (0,)
        conn.rollback()

        # Appends continue from the head after a purge.
        _append_audit(conn, 3, h2, "2030-01-01T00:00:01Z")
        conn.commit()


def test_credit_ledger_is_append_only(test_db_url):
    """Migration 0007: Credit_Ledger CHECKs and append-only trigger (Req 11.9, 13.1)."""
    command.upgrade(_alembic_config(test_db_url), "head")

    with _connect(test_db_url) as conn:
        def new_user() -> uuid.UUID:
            # 0011 dropped users.email; rows carry email_hmac / email_ct (values are opaque here).
            return conn.execute(
                "INSERT INTO users (email_hmac, email_ct, password_hash) VALUES (%s, %s, 'x') RETURNING id",
                (hashlib.sha256(uuid.uuid4().bytes).hexdigest(), b"ct"),
            ).fetchone()[0]

        user_id, other_id = new_user(), new_user()

        def add(kind, amount, reservation_id=None, user=None, reason=None) -> int:
            return conn.execute(
                "INSERT INTO credit_ledger (user_id, kind, amount, reservation_id, actor_id, reason) "
                "VALUES (%s, %s, %s, %s, 'system', %s) RETURNING id",
                (user or user_id, kind, amount, reservation_id, reason),
            ).fetchone()[0]

        grant = add("grant", 100)
        reservation = add("reserve", 40)
        add("debit", 30, reservation)
        add("release", 10, reservation)
        add("adjust", -5, reason="support correction")
        conn.commit()

        rejected = [
            (psycopg.errors.CheckViolation, lambda: add("grant", 0)),
            (psycopg.errors.CheckViolation, lambda: add("grant", -1)),  # only adjust is signed
            (psycopg.errors.CheckViolation, lambda: add("debit", 5)),  # settles no reservation
            (psycopg.errors.CheckViolation, lambda: add("adjust", 5)),  # no reason
            (psycopg.errors.IntegrityConstraintViolation, lambda: add("release", 5, grant)),  # not a reserve row
            (psycopg.errors.IntegrityConstraintViolation, lambda: add("debit", 5, reservation, user=other_id)),
            (psycopg.errors.InsufficientPrivilege, lambda: conn.execute("UPDATE credit_ledger SET amount = 1")),
            (psycopg.errors.InsufficientPrivilege, lambda: conn.execute("DELETE FROM credit_ledger")),
            (psycopg.errors.InsufficientPrivilege, lambda: conn.execute("TRUNCATE credit_ledger")),
            # ON DELETE CASCADE from users is guarded too.
            (
                psycopg.errors.InsufficientPrivilege,
                lambda: conn.execute("DELETE FROM users WHERE id = %s", (user_id,)),
            ),
        ]
        for error, statement in rejected:
            with pytest.raises(error):
                statement()
            conn.rollback()

        count = "SELECT count(*) FROM credit_ledger WHERE user_id = %s"
        assert conn.execute(count, (user_id,)).fetchone() == (5,)

        # Account deletion: DELETE is allowed only while ddi.ledger_erase is on.
        conn.execute("SET LOCAL ddi.ledger_erase = 'on'")
        conn.execute("DELETE FROM users WHERE id = %s", (user_id,))
        conn.commit()
        assert conn.execute(count, (user_id,)).fetchone() == (0,)
