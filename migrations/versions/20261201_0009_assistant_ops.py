"""Assistant and operations: conversations, messages, support requests, admin alerts, cap changes.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-01 10:40:00.000000

* ``assistant_conversations`` has exactly one owner: ``user_id`` or ``anon_key``
  (SHA-256 of an anonymous browser token, never an IP address).
* ``assistant_messages.content_ct`` is ciphertext of the redacted text; only
  assistant replies carry ``cost_usd`` (Req 27.4, 27.5).
* ``support_requests`` stores a transcript only with consent (CHECK, Req 27.8).
* ``admin_alerts`` hold PII-free payloads; a partial index serves the
  unacknowledged list (Req 23.1, 23.9).
* ``cap_changes`` records Admin cost-cap changes with a non-blank reason (Req 28.12).
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0009'
down_revision: str | Sequence[str] | None = '0008'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _created_at() -> sa.Column:
    return sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False)


def _uuid_pk() -> sa.Column:
    return sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False)


def _user_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ['user_id'], ['users.id'], name=op.f(f'fk_{table}_user_id_users'), ondelete='CASCADE',
    )


def upgrade() -> None:
    op.create_table(
        'assistant_conversations',
        _uuid_pk(),
        sa.Column('user_id', sa.UUID(), nullable=True),
        sa.Column('anon_key', sa.CHAR(length=64), nullable=True),
        _created_at(),
        sa.Column('last_message_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('(user_id IS NULL) <> (anon_key IS NULL)', name=op.f('ck_assistant_conversations_owner')),
        _user_fk('assistant_conversations'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_assistant_conversations')),
    )
    op.create_index(op.f('ix_assistant_conversations_user_id'), 'assistant_conversations', ['user_id'], unique=False)
    op.create_index(op.f('ix_assistant_conversations_anon_key'), 'assistant_conversations', ['anon_key'], unique=False)
    op.create_index(
        op.f('ix_assistant_conversations_last_message_at'), 'assistant_conversations', ['last_message_at'],
        unique=False,
    )

    op.create_table(
        'assistant_messages',
        _uuid_pk(),
        sa.Column('conversation_id', sa.UUID(), nullable=False),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('content_ct', sa.LargeBinary(), nullable=False),
        sa.Column('cost_usd', sa.Numeric(precision=12, scale=6), nullable=True),
        _created_at(),
        sa.CheckConstraint("role IN ('user', 'assistant')", name=op.f('ck_assistant_messages_role')),
        sa.CheckConstraint('cost_usd IS NULL OR cost_usd >= 0', name=op.f('ck_assistant_messages_cost_non_negative')),
        sa.CheckConstraint(
            "role = 'assistant' OR cost_usd IS NULL", name=op.f('ck_assistant_messages_cost_assistant_only'),
        ),
        sa.ForeignKeyConstraint(
            ['conversation_id'], ['assistant_conversations.id'],
            name=op.f('fk_assistant_messages_conversation_id_assistant_conversations'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_assistant_messages')),
    )
    op.create_index(
        'ix_assistant_messages_conversation_id_created_at', 'assistant_messages',
        ['conversation_id', 'created_at'], unique=False,
    )

    op.create_table(
        'support_requests',
        _uuid_pk(),
        sa.Column('user_id', sa.UUID(), nullable=True),
        sa.Column('contact_email_ct', sa.LargeBinary(), nullable=False),
        sa.Column('message_ct', sa.LargeBinary(), nullable=False),
        sa.Column('transcript_consent', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('transcript_ct', sa.LargeBinary(), nullable=True),
        _created_at(),
        sa.CheckConstraint(
            'transcript_ct IS NULL OR transcript_consent',
            name=op.f('ck_support_requests_transcript_requires_consent'),
        ),
        _user_fk('support_requests'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_support_requests')),
    )
    op.create_index(op.f('ix_support_requests_user_id'), 'support_requests', ['user_id'], unique=False)

    op.create_table(
        'admin_alerts',
        _uuid_pk(),
        sa.Column('kind', sa.String(length=64), nullable=False),
        sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()),
                  server_default=sa.text("'{}'::jsonb"), nullable=False),
        _created_at(),
        sa.Column('email_attempts', sa.Integer(), server_default='0', nullable=False),
        sa.Column('email_sent_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('acknowledged_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('acknowledged_by', sa.String(length=64), nullable=True),
        sa.CheckConstraint('email_attempts >= 0', name=op.f('ck_admin_alerts_email_attempts_non_negative')),
        sa.CheckConstraint(
            '(acknowledged_at IS NULL) = (acknowledged_by IS NULL)', name=op.f('ck_admin_alerts_acknowledged_pair'),
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_admin_alerts')),
    )
    op.create_index(
        'ix_admin_alerts_unacknowledged', 'admin_alerts', ['created_at'], unique=False,
        postgresql_where=sa.text('acknowledged_at IS NULL'),
    )

    op.create_table(
        'cap_changes',
        _uuid_pk(),
        sa.Column('actor_id', sa.String(length=64), nullable=False),
        sa.Column('cap_name', sa.String(length=128), nullable=False),
        sa.Column('cap_scope', sa.String(length=16), nullable=False),
        sa.Column('previous_usd', sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column('new_usd', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('reason', sa.String(length=500), nullable=False),
        sa.Column('changed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("cap_scope IN ('per_user', 'per_ip', 'platform')", name=op.f('ck_cap_changes_cap_scope')),
        sa.CheckConstraint('new_usd >= 0 AND new_usd <= 100000', name=op.f('ck_cap_changes_new_usd_range')),
        sa.CheckConstraint(
            'previous_usd IS NULL OR (previous_usd >= 0 AND previous_usd <= 100000)',
            name=op.f('ck_cap_changes_previous_usd_range'),
        ),
        sa.CheckConstraint('length(btrim(reason)) > 0', name=op.f('ck_cap_changes_reason_not_blank')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_cap_changes')),
    )
    op.create_index(
        'ix_cap_changes_cap_name_changed_at', 'cap_changes', ['cap_name', 'changed_at'], unique=False,
    )


def downgrade() -> None:
    op.drop_index('ix_cap_changes_cap_name_changed_at', table_name='cap_changes')
    op.drop_table('cap_changes')
    op.drop_index('ix_admin_alerts_unacknowledged', table_name='admin_alerts')
    op.drop_table('admin_alerts')
    op.drop_index(op.f('ix_support_requests_user_id'), table_name='support_requests')
    op.drop_table('support_requests')
    op.drop_index('ix_assistant_messages_conversation_id_created_at', table_name='assistant_messages')
    op.drop_table('assistant_messages')
    op.drop_index(op.f('ix_assistant_conversations_last_message_at'), table_name='assistant_conversations')
    op.drop_index(op.f('ix_assistant_conversations_anon_key'), table_name='assistant_conversations')
    op.drop_index(op.f('ix_assistant_conversations_user_id'), table_name='assistant_conversations')
    op.drop_table('assistant_conversations')
