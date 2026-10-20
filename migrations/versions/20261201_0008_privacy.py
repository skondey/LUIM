"""Privacy: export/deletion requests, deletion steps, pseudonymous financial records (Req 21, 22.3).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-01 10:30:00.000000

* ``privacy_requests`` has a partial unique index on ``(user_id, kind)`` for
  status pending / in_progress, so a user has at most one open export and one
  open deletion (Req 21.6).
* ``deletion_steps`` is keyed by ``(request_id, step)``; the step runner retries
  failed steps via ``next_attempt_at`` (Req 21.5).
* ``pseudonym_financial`` receives the ``purchases`` rows of a deleted account
  (``purchases.user_id`` is ON DELETE RESTRICT, migration 0007). It carries a
  random ``pseudonym_id`` and no user, purchase, session or provider id (Req 21.3).
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0008'
down_revision: str | Sequence[str] | None = '0007'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _updated_at() -> sa.Column:
    return sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False)


def _uuid_pk() -> sa.Column:
    return sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False)


def upgrade() -> None:
    op.create_table(
        'privacy_requests',
        _uuid_pk(),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('status', sa.String(length=16), server_default='pending', nullable=False),
        sa.Column('requested_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('file_key', sa.String(length=255), nullable=True),
        _updated_at(),
        sa.CheckConstraint("kind IN ('export', 'deletion')", name=op.f('ck_privacy_requests_kind')),
        sa.CheckConstraint(
            "status IN ('pending', 'in_progress', 'completed', 'failed')", name=op.f('ck_privacy_requests_status'),
        ),
        sa.CheckConstraint(
            "kind = 'export' OR file_key IS NULL", name=op.f('ck_privacy_requests_file_key_export_only'),
        ),
        sa.CheckConstraint(
            "status <> 'completed' OR completed_at IS NOT NULL", name=op.f('ck_privacy_requests_completed_at'),
        ),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'], name=op.f('fk_privacy_requests_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_privacy_requests')),
    )
    op.create_index(op.f('ix_privacy_requests_user_id'), 'privacy_requests', ['user_id'], unique=False)
    op.create_index(
        'uq_privacy_requests_user_id_kind_open', 'privacy_requests', ['user_id', 'kind'], unique=True,
        postgresql_where=sa.text("status IN ('pending', 'in_progress')"),
    )

    op.create_table(
        'deletion_steps',
        sa.Column('request_id', sa.UUID(), nullable=False),
        sa.Column('step', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=16), server_default='pending', nullable=False),
        sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
        sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('last_alert_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        _updated_at(),
        sa.CheckConstraint(
            "step IN ('cancel_subscriptions', 'delete_voice_provider', 'delete_media', 'delete_rows', "
            "'pseudonymise_financial', 'confirm_email', 'erase_email')",
            name=op.f('ck_deletion_steps_step'),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'in_progress', 'succeeded', 'failed')", name=op.f('ck_deletion_steps_status'),
        ),
        sa.CheckConstraint('attempts >= 0', name=op.f('ck_deletion_steps_attempts_non_negative')),
        sa.ForeignKeyConstraint(
            ['request_id'], ['privacy_requests.id'],
            name=op.f('fk_deletion_steps_request_id_privacy_requests'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('request_id', 'step', name=op.f('pk_deletion_steps')),
    )
    op.create_index(op.f('ix_deletion_steps_next_attempt_at'), 'deletion_steps', ['next_attempt_at'], unique=False)

    op.create_table(
        'pseudonym_financial',
        _uuid_pk(),
        sa.Column('pseudonym_id', sa.UUID(), nullable=False),
        sa.Column('plan_id', sa.String(length=255), nullable=False),
        sa.Column('plan_type', sa.String(length=16), nullable=False),
        sa.Column('amount', sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column('currency', sa.CHAR(length=3), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('status_changed_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('moved_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(
            "plan_type IN ('course', 'subscription', 'credit_pack')", name=op.f('ck_pseudonym_financial_plan_type'),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'paid', 'failed', 'expired', 'cancelled', 'refunded', 'disputed')",
            name=op.f('ck_pseudonym_financial_status'),
        ),
        sa.CheckConstraint('amount > 0', name=op.f('ck_pseudonym_financial_amount_positive')),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f('ck_pseudonym_financial_currency_iso4217')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_pseudonym_financial')),
    )
    op.create_index(op.f('ix_pseudonym_financial_pseudonym_id'), 'pseudonym_financial', ['pseudonym_id'], unique=False)
    op.create_index(
        op.f('ix_pseudonym_financial_status_changed_at'), 'pseudonym_financial', ['status_changed_at'], unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f('ix_pseudonym_financial_status_changed_at'), table_name='pseudonym_financial')
    op.drop_index(op.f('ix_pseudonym_financial_pseudonym_id'), table_name='pseudonym_financial')
    op.drop_table('pseudonym_financial')
    op.drop_index(op.f('ix_deletion_steps_next_attempt_at'), table_name='deletion_steps')
    op.drop_table('deletion_steps')
    op.drop_index('uq_privacy_requests_user_id_kind_open', table_name='privacy_requests')
    op.drop_index(op.f('ix_privacy_requests_user_id'), table_name='privacy_requests')
    op.drop_table('privacy_requests')
