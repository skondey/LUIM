"""Branding and learning records: Org_Branding, overrides, Brand_Assets, learning tables, run snapshot.

Revision ID: 0012
Revises: 0011
Create Date: 2027-01-15 09:00:00.000000

luim-rebrand-and-custom-branding, design "Tables (migration 0012)" (Req 32.1-32.3, 32.6-32.9).

* ``org_branding``: one row (id 1). Seeded with no field set (``values = '{}'``,
  ``locked_fields = '[]'``, version 0), so the Effective_Branding equals the
  Default_Branding until an Admin saves a change (Req 32.2).
* ``user_branding_override``: at most one row per user; none is created here.
* ``brand_assets``: uploaded images; ``storage_key`` is unique; user rows go with
  the account (CASCADE), the uploader reference is cleared (SET NULL).
* ``lesson_completions``, ``learning_events``, ``saved_courses``,
  ``learner_goals``, ``course_completions``: per-user learning records, all
  CASCADE from ``users``, every ``course_slug`` checked against the slug rule of
  ``courses.slug``. No rows are written for existing users (Req 32.6).
* ``generation_runs.render_branding_snapshot``: nullable JSONB. Existing runs keep
  NULL and render with the Default_Branding fields (Req 32.4).

Nothing else is created, altered or written. Alembic runs the revision in one
transaction on PostgreSQL, so a failure rolls back every step (Req 32.7).

Downgrade drops the added column and then the eight tables in reverse dependency
order. Pre-existing tables, columns and rows are not touched. All branding and
learning data recorded after the upgrade is deleted (deployment guide, Req 32.5).
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0012'
down_revision: str | Sequence[str] | None = '0011'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The slug rule of courses.slug (ddi_ai.db.tables.COURSE_SLUG_CHECK).
_COURSE_SLUG_CHECK = "course_slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'"
_LEARNING_TABLES = ('lesson_completions', 'learning_events', 'saved_courses', 'learner_goals', 'course_completions')


def _jsonb(name: str, default: str) -> sa.Column:
    # "values" is an SQL keyword: always quoted, as in ddi_ai.db.tables.
    return sa.Column(
        name, postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text(f"'{default}'::jsonb"),
        nullable=False, quote=True if name == 'values' else None,
    )


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False)


def _user_fk(table: str, column: str = 'user_id', *, ondelete: str = 'CASCADE') -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], ['users.id'], name=op.f(f'fk_{table}_{column}_users'), ondelete=ondelete,
    )


def _slug_check(table: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(_COURSE_SLUG_CHECK, name=op.f(f'ck_{table}_course_slug'))


def upgrade() -> None:
    # --- branding ------------------------------------------------------------------------
    op.create_table(
        'org_branding',
        sa.Column('id', sa.SmallInteger(), server_default='1', autoincrement=False, nullable=False),
        _jsonb('values', '{}'),
        _jsonb('locked_fields', '[]'),
        sa.Column('version', sa.Integer(), server_default='0', nullable=False),
        sa.Column('updated_by', sa.UUID(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint('id = 1', name=op.f('ck_org_branding_single_row')),
        sa.CheckConstraint(
            "jsonb_typeof(locked_fields) = 'array'", name=op.f('ck_org_branding_locked_fields_array'),
        ),
        sa.CheckConstraint('version >= 0', name=op.f('ck_org_branding_version_non_negative')),
        _user_fk('org_branding', 'updated_by', ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_org_branding')),
    )
    # The single row with no field set (Req 32.2). The single_row check allows only this row.
    op.execute(
        'INSERT INTO org_branding (id, "values", locked_fields, version) '
        "VALUES (1, '{}'::jsonb, '[]'::jsonb, 0)"
    )

    op.create_table(
        'user_branding_override',
        sa.Column('user_id', sa.UUID(), nullable=False),
        _jsonb('values', '{}'),
        sa.Column('version', sa.Integer(), server_default='0', nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint('version >= 0', name=op.f('ck_user_branding_override_version_non_negative')),
        _user_fk('user_branding_override'),
        sa.PrimaryKeyConstraint('user_id', name=op.f('pk_user_branding_override')),
    )

    op.create_table(
        'brand_assets',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('owner_kind', sa.String(length=8), nullable=False),
        sa.Column('owner_user_id', sa.UUID(), nullable=True),
        sa.Column('uploaded_by', sa.UUID(), nullable=True),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('format', sa.String(length=8), nullable=False),
        sa.Column('rep_color', sa.CHAR(length=7), nullable=True),
        sa.Column('opaque', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('width', sa.Integer(), nullable=False),
        sa.Column('height', sa.Integer(), nullable=False),
        sa.Column('byte_size', sa.Integer(), nullable=False),
        sa.Column('sha256', sa.CHAR(length=64), nullable=False),
        sa.Column('storage_key', sa.String(length=255), nullable=False),
        _now('created_at'),
        sa.CheckConstraint("owner_kind IN ('org', 'user')", name=op.f('ck_brand_assets_owner_kind')),
        sa.CheckConstraint("role IN ('logo', 'brand_mark', 'hero_art')", name=op.f('ck_brand_assets_role')),
        sa.CheckConstraint("format IN ('png', 'jpeg', 'webp')", name=op.f('ck_brand_assets_format')),
        sa.CheckConstraint(
            "rep_color IS NULL OR rep_color ~ '^#[0-9a-f]{6}$'", name=op.f('ck_brand_assets_rep_color'),
        ),
        sa.CheckConstraint(
            "(role = 'logo') = (rep_color IS NOT NULL)", name=op.f('ck_brand_assets_logo_rep_color'),
        ),
        sa.CheckConstraint('width BETWEEN 1 AND 4096', name=op.f('ck_brand_assets_width')),
        sa.CheckConstraint('height BETWEEN 1 AND 4096', name=op.f('ck_brand_assets_height')),
        sa.CheckConstraint('byte_size > 0', name=op.f('ck_brand_assets_byte_size_positive')),
        sa.CheckConstraint(
            "(owner_kind = 'user') = (owner_user_id IS NOT NULL)", name=op.f('ck_brand_assets_owner_user'),
        ),
        _user_fk('brand_assets', 'owner_user_id'),
        _user_fk('brand_assets', 'uploaded_by', ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_brand_assets')),
        sa.UniqueConstraint('storage_key', name=op.f('uq_brand_assets_storage_key')),
    )
    op.create_index(op.f('ix_brand_assets_owner_user_id'), 'brand_assets', ['owner_user_id'], unique=False)
    op.create_index(op.f('ix_brand_assets_created_at'), 'brand_assets', ['created_at'], unique=False)

    # --- learning records ----------------------------------------------------------------
    op.create_table(
        'lesson_completions',
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('course_slug', sa.String(length=255), nullable=False),
        sa.Column('lesson_id', sa.String(length=32), nullable=False),
        _now('completed_at'),
        _slug_check('lesson_completions'),
        _user_fk('lesson_completions'),
        sa.PrimaryKeyConstraint('user_id', 'course_slug', 'lesson_id', name=op.f('pk_lesson_completions')),
    )

    op.create_table(
        'learning_events',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('course_slug', sa.String(length=255), nullable=False),
        sa.Column('lesson_id', sa.String(length=32), nullable=True),
        sa.Column('season', sa.SmallInteger(), nullable=True),
        _now('occurred_at'),
        sa.CheckConstraint(
            "kind IN ('lesson_completed', 'lab_passed', 'quiz_submitted')", name=op.f('ck_learning_events_kind'),
        ),
        _slug_check('learning_events'),
        _user_fk('learning_events'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_learning_events')),
    )
    op.create_index(
        'ix_learning_events_user_id_occurred_at', 'learning_events',
        ['user_id', sa.text('occurred_at DESC')], unique=False,
    )
    op.create_index(
        'ix_learning_events_user_id_course_slug_occurred_at', 'learning_events',
        ['user_id', 'course_slug', sa.text('occurred_at DESC')], unique=False,
    )

    op.create_table(
        'saved_courses',
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('course_slug', sa.String(length=255), nullable=False),
        _now('saved_at'),
        _slug_check('saved_courses'),
        _user_fk('saved_courses'),
        sa.PrimaryKeyConstraint('user_id', 'course_slug', name=op.f('pk_saved_courses')),
    )

    op.create_table(
        'learner_goals',
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('weekly_goal', sa.SmallInteger(), nullable=True),
        sa.Column('milestone_text_ct', sa.LargeBinary(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint('weekly_goal BETWEEN 1 AND 7', name=op.f('ck_learner_goals_weekly_goal_range')),
        _user_fk('learner_goals'),
        sa.PrimaryKeyConstraint('user_id', name=op.f('pk_learner_goals')),
    )

    op.create_table(
        'course_completions',
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('course_slug', sa.String(length=255), nullable=False),
        sa.Column('completed_on', sa.Date(), nullable=False),
        _now('recorded_at'),
        _slug_check('course_completions'),
        _user_fk('course_completions'),
        sa.PrimaryKeyConstraint('user_id', 'course_slug', name=op.f('pk_course_completions')),
    )

    # --- Render_Branding_Snapshot on runs (nullable: existing rows stay NULL) ---------------
    op.add_column(
        'generation_runs',
        sa.Column('render_branding_snapshot', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column('generation_runs', 'render_branding_snapshot')

    # Learning tables reference only users; their indexes go with them.
    op.drop_index('ix_learning_events_user_id_course_slug_occurred_at', table_name='learning_events')
    op.drop_index('ix_learning_events_user_id_occurred_at', table_name='learning_events')
    for table in reversed(_LEARNING_TABLES):
        op.drop_table(table)

    op.drop_index(op.f('ix_brand_assets_created_at'), table_name='brand_assets')
    op.drop_index(op.f('ix_brand_assets_owner_user_id'), table_name='brand_assets')
    op.drop_table('brand_assets')
    op.drop_table('user_branding_override')
    op.drop_table('org_branding')
