"""Practice exam runs: the practice_exam_runs table for Exam_Runs.

Revision ID: 0013
Revises: 0012
Create Date: 2027-02-01 09:00:00.000000

luim-advisor-and-course-creation, design "Data Models" and "Migration 0013" (Req 12.5, 12.9,
12.10, 15.5).

* ``practice_exam_runs``: one row per Exam_Run. ``user_id`` is CASCADE from ``users``.
  ``previous_run_id`` references the same table and is SET NULL on delete. ``question_ids``
  holds ``kept_question_ids`` followed by ``new_question_ids``, in presented order.
  ``started_at`` is the only time column. Runs have no time limit and no deadline.
  ``status`` is one of ``open``, ``submitted``, ``void``.
* ``ix_practice_exam_runs_user_id_course_slug_started_at`` serves the previous-run and
  seen-question lookups of a Repeat_Attempt (Req 15.1). ``ix_practice_exam_runs_previous_run_id``
  serves the self-reference.

* ``results`` (nullable JSONB) holds the per-question results of a timely submission:
  ``question_id``, ``answered``, ``correct``, ``earned`` and ``points`` only. It holds no answer,
  option or explanation.

The table holds question ids, counts, times, the score and those per-question results. It holds no
Answer_Key and no answer. Nothing else is created, altered or written.

Downgrade drops the two indexes and then the table. Pre-existing tables, columns and rows are not
touched. Run rows recorded after the upgrade are deleted by the downgrade.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0013'
down_revision: str | Sequence[str] | None = '0012'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = 'practice_exam_runs'


def _jsonb() -> postgresql.JSONB:
    return postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('course_slug', sa.String(length=255), nullable=False),
        sa.Column('question_ids', _jsonb(), nullable=False),
        sa.Column('kept_question_ids', _jsonb(), nullable=False),
        sa.Column('new_question_ids', _jsonb(), nullable=False),
        sa.Column('previous_run_id', sa.UUID(), nullable=True),
        sa.Column('count', sa.Integer(), nullable=False),
        sa.Column('pass_mark', sa.Float(), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('submitted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('earned', sa.Float(), nullable=True),
        sa.Column('total', sa.Float(), nullable=True),
        sa.Column('passed', sa.Boolean(), nullable=True),
        sa.Column('results', _jsonb(), nullable=True),
        sa.CheckConstraint(
            "status IN ('open', 'submitted', 'void')", name=op.f('ck_practice_exam_runs_status'),
        ),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'], name=op.f('fk_practice_exam_runs_user_id_users'), ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['previous_run_id'], ['practice_exam_runs.id'],
            name=op.f('fk_practice_exam_runs_previous_run_id_practice_exam_runs'), ondelete='SET NULL',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_practice_exam_runs')),
    )
    op.create_index(
        op.f('ix_practice_exam_runs_previous_run_id'), _TABLE, ['previous_run_id'], unique=False,
    )
    op.create_index(
        'ix_practice_exam_runs_user_id_course_slug_started_at', _TABLE,
        ['user_id', 'course_slug', 'started_at'], unique=False,
    )


def downgrade() -> None:
    op.drop_index('ix_practice_exam_runs_user_id_course_slug_started_at', table_name=_TABLE)
    op.drop_index(op.f('ix_practice_exam_runs_previous_run_id'), table_name=_TABLE)
    op.drop_table(_TABLE)
