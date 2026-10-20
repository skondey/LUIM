"""Audit log: hash-chained audit_log, audit_head, audit_anchor, guard triggers, audit_purge() (Req 20, 22.3).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-01 10:10:00.000000

* ``audit_head`` and ``audit_anchor`` are single-row tables seeded with
  ``(seq 0, sha256("ddi-ai-audit-genesis"))``. The first entry chains to the
  genesis value (Req 20.2); after a purge the oldest remaining entry chains to
  the anchor (Req 22.3).
* Triggers make the log append-only (Req 20.7):

  - ``audit_log`` INSERT must extend the head (``seq = head.seq + 1``,
    ``prev_hash = head.hash``); UPDATE and TRUNCATE are always rejected;
    DELETE only while ``ddi.audit_purge = on``.
  - ``audit_head`` may only advance by one, to the hash of an existing entry.
  - ``audit_anchor`` may only move forward while ``ddi.audit_purge = on``.

* ``audit_purge(before)`` (SECURITY DEFINER) deletes the oldest contiguous
  run of entries older than ``before``, after checking that run links to the
  current anchor with no gap, and moves the anchor to its last entry. It sets
  ``ddi.audit_purge`` transaction-locally and returns the number deleted.

Any role can ``SET ddi.audit_purge = on``, so the setting is a guard against
accidental changes, not an access boundary. A DELETE outside ``audit_purge``
leaves the anchor behind, which chain verification (Req 20.5) reports.
"""
from __future__ import annotations

import hashlib
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0006'
down_revision: str | Sequence[str] | None = '0005'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen here (not imported) so this revision never changes; equals
# ddi_ai.db.tables.AUDIT_GENESIS_HASH.
_GENESIS_HASH = hashlib.sha256(b'ddi-ai-audit-genesis').hexdigest()

_AUDIT_LOG_GUARD = """
CREATE FUNCTION audit_log_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    head_seq bigint;
    head_hash char(64);
BEGIN
    IF TG_OP = 'INSERT' THEN
        SELECT h.seq, h.hash INTO head_seq, head_hash FROM audit_head AS h WHERE h.id = 1;
        IF NEW.seq IS DISTINCT FROM head_seq + 1 OR NEW.prev_hash IS DISTINCT FROM head_hash THEN
            RAISE EXCEPTION 'audit_log: entry % does not extend the chain head (seq %)', NEW.seq, head_seq
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP = 'DELETE' AND current_setting('ddi.audit_purge', true) = 'on' THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'audit_log is append-only: % rejected', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$
"""

_AUDIT_HEAD_GUARD = """
CREATE FUNCTION audit_head_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE'
       AND NEW.id = OLD.id
       AND NEW.seq = OLD.seq + 1
       AND EXISTS (SELECT 1 FROM audit_log AS l WHERE l.seq = NEW.seq AND l.hash = NEW.hash) THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'audit_head may only advance to the next appended entry: % rejected', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$
"""

_AUDIT_ANCHOR_GUARD = """
CREATE FUNCTION audit_anchor_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE'
       AND current_setting('ddi.audit_purge', true) = 'on'
       AND NEW.id = OLD.id
       AND NEW.seq >= OLD.seq THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'audit_anchor is moved only by audit_purge(): % rejected', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$
"""

# Lock order matches append (audit_head first), so purge and append serialise.
# Entries are purged as a prefix: up to the entry before the first one still in
# its period, so sequence numbers of the remaining entries stay contiguous.
_AUDIT_PURGE = """
CREATE FUNCTION audit_purge(before timestamptz) RETURNS bigint
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    anchor_seq bigint;
    anchor_hash char(64);
    cutoff bigint;
    last_hash char(64);
    in_range bigint;
    linked bigint;
    purged bigint;
BEGIN
    IF audit_purge.before IS NULL THEN
        RAISE EXCEPTION 'audit_purge: before must not be NULL' USING ERRCODE = 'null_value_not_allowed';
    END IF;

    PERFORM 1 FROM audit_head AS h WHERE h.id = 1 FOR UPDATE;
    SELECT a.seq, a.hash INTO anchor_seq, anchor_hash FROM audit_anchor AS a WHERE a.id = 1 FOR UPDATE;

    SELECT COALESCE(
        (SELECT min(l.seq) - 1 FROM audit_log AS l WHERE l.ts >= audit_purge.before),
        (SELECT max(l.seq) FROM audit_log AS l)
    ) INTO cutoff;
    IF cutoff IS NULL OR cutoff <= anchor_seq THEN
        RETURN 0;
    END IF;

    -- The purged run must be anchor_seq+1 .. cutoff, each entry linked to the one before.
    SELECT count(*),
           count(*) FILTER (WHERE r.seq = anchor_seq + r.rn
                              AND r.prev_hash = COALESCE(r.prior_hash, anchor_hash))
      INTO in_range, linked
      FROM (SELECT l.seq, l.prev_hash,
                   lag(l.hash) OVER (ORDER BY l.seq) AS prior_hash,
                   row_number() OVER (ORDER BY l.seq) AS rn
              FROM audit_log AS l
             WHERE l.seq <= cutoff) AS r;
    IF in_range <> cutoff - anchor_seq OR linked <> in_range THEN
        RAISE EXCEPTION 'audit_purge: chain broken between seq % and %; nothing purged', anchor_seq, cutoff
            USING ERRCODE = 'data_corrupted';
    END IF;

    SELECT l.hash INTO last_hash FROM audit_log AS l WHERE l.seq = cutoff;
    IF EXISTS (SELECT 1 FROM audit_log AS l WHERE l.seq = cutoff + 1 AND l.prev_hash <> last_hash) THEN
        RAISE EXCEPTION 'audit_purge: entry % does not chain to entry %; nothing purged', cutoff + 1, cutoff
            USING ERRCODE = 'data_corrupted';
    END IF;

    PERFORM set_config('ddi.audit_purge', 'on', true);
    DELETE FROM audit_log AS l WHERE l.seq <= cutoff;
    GET DIAGNOSTICS purged = ROW_COUNT;
    UPDATE audit_anchor SET seq = cutoff, hash = last_hash WHERE id = 1;
    PERFORM set_config('ddi.audit_purge', 'off', true);
    RETURN purged;
END;
$$
"""


def upgrade() -> None:
    # --- tables ------------------------------------------------------------------
    op.create_table(
        'audit_log',
        sa.Column('seq', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('ts', postgresql.TIMESTAMP(timezone=True, precision=3), nullable=False),
        sa.Column('actor_id', sa.String(length=64), nullable=False),
        sa.Column('target_id', sa.String(length=64), nullable=True),
        sa.Column('action', sa.String(length=64), nullable=False),
        sa.Column('outcome', sa.String(length=16), nullable=False),
        sa.Column('source_ip', postgresql.INET(), nullable=True),
        sa.Column('details', postgresql.JSONB(astext_type=sa.Text()),
                  server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('prev_hash', sa.CHAR(length=64), nullable=False),
        sa.Column('hash', sa.CHAR(length=64), nullable=False),
        sa.CheckConstraint("outcome IN ('success', 'failure')", name=op.f('ck_audit_log_outcome')),
        sa.CheckConstraint('seq >= 1', name=op.f('ck_audit_log_seq_positive')),
        sa.PrimaryKeyConstraint('seq', name=op.f('pk_audit_log')),
    )
    op.create_index(op.f('ix_audit_log_ts'), 'audit_log', ['ts'], unique=False)

    for table in ('audit_head', 'audit_anchor'):
        op.create_table(
            table,
            sa.Column('id', sa.SmallInteger(), server_default='1', autoincrement=False, nullable=False),
            sa.Column('seq', sa.BigInteger(), nullable=False),
            sa.Column('hash', sa.CHAR(length=64), nullable=False),
            sa.CheckConstraint('id = 1', name=op.f(f'ck_{table}_single_row')),
            sa.CheckConstraint('seq >= 0', name=op.f(f'ck_{table}_seq_non_negative')),
            sa.PrimaryKeyConstraint('id', name=op.f(f'pk_{table}')),
        )
        # Seeded before the guard triggers exist; INSERT is not guarded anyway
        # (the single_row check allows only this row).
        op.execute(f"INSERT INTO {table} (id, seq, hash) VALUES (1, 0, '{_GENESIS_HASH}')")

    # --- guard triggers ------------------------------------------------------------
    op.execute(_AUDIT_LOG_GUARD)
    op.execute(
        'CREATE TRIGGER audit_log_guard BEFORE INSERT OR UPDATE OR DELETE ON audit_log '
        'FOR EACH ROW EXECUTE FUNCTION audit_log_guard()'
    )
    op.execute(
        'CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log '
        'FOR EACH STATEMENT EXECUTE FUNCTION audit_log_guard()'
    )

    op.execute(_AUDIT_HEAD_GUARD)
    op.execute(
        'CREATE TRIGGER audit_head_guard BEFORE UPDATE OR DELETE ON audit_head '
        'FOR EACH ROW EXECUTE FUNCTION audit_head_guard()'
    )
    op.execute(
        'CREATE TRIGGER audit_head_no_truncate BEFORE TRUNCATE ON audit_head '
        'FOR EACH STATEMENT EXECUTE FUNCTION audit_head_guard()'
    )

    op.execute(_AUDIT_ANCHOR_GUARD)
    op.execute(
        'CREATE TRIGGER audit_anchor_guard BEFORE UPDATE OR DELETE ON audit_anchor '
        'FOR EACH ROW EXECUTE FUNCTION audit_anchor_guard()'
    )
    op.execute(
        'CREATE TRIGGER audit_anchor_no_truncate BEFORE TRUNCATE ON audit_anchor '
        'FOR EACH STATEMENT EXECUTE FUNCTION audit_anchor_guard()'
    )

    # --- purge -------------------------------------------------------------------
    op.execute(_AUDIT_PURGE)
    # SECURITY DEFINER: only the owner (the migration role) and roles granted
    # EXECUTE explicitly may call it.
    op.execute('REVOKE ALL ON FUNCTION audit_purge(timestamptz) FROM PUBLIC')


def downgrade() -> None:
    op.execute('DROP FUNCTION IF EXISTS audit_purge(timestamptz)')
    # Dropping a table drops its triggers.
    op.drop_table('audit_anchor')
    op.drop_table('audit_head')
    op.drop_index(op.f('ix_audit_log_ts'), table_name='audit_log')
    op.drop_table('audit_log')
    op.execute('DROP FUNCTION IF EXISTS audit_anchor_guard()')
    op.execute('DROP FUNCTION IF EXISTS audit_head_guard()')
    op.execute('DROP FUNCTION IF EXISTS audit_log_guard()')
