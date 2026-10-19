"""Add voice_verification_challenges: live random-phrase checks (Req 11.2).

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-01 10:00:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0004'
down_revision: str | Sequence[str] | None = '0003'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'voice_verification_challenges',
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('profile_id', sa.UUID(), nullable=False),
        sa.Column('phrase', sa.Text(), nullable=False),
        sa.Column('phrase_sha256', sa.String(length=64), nullable=False),
        sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by', sa.String(length=255), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(
            'attempts >= 0', name=op.f('ck_voice_verification_challenges_attempts_non_negative')
        ),
        sa.ForeignKeyConstraint(
            ['profile_id'], ['voice_profiles.id'],
            name=op.f('fk_voice_verification_challenges_profile_id_voice_profiles'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_voice_verification_challenges')),
    )
    op.create_index(
        op.f('ix_voice_verification_challenges_profile_id'),
        'voice_verification_challenges', ['profile_id'], unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f('ix_voice_verification_challenges_profile_id'), table_name='voice_verification_challenges'
    )
    op.drop_table('voice_verification_challenges')
