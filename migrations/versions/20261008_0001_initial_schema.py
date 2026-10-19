"""Initial schema: voice_profiles, courses, generation_runs, documents (RAG).

Enables the pgvector extension (idempotent) and creates an HNSW cosine index
on documents.embedding. Downgrade drops the tables but leaves the vector
extension in place, since other objects in the database may depend on it.

Revision ID: 0001
Revises:
Create Date: 2026-10-08 22:09:17.448312

"""
from __future__ import annotations

from collections.abc import Sequence

import pgvector.sqlalchemy
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0001'
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Must run before any table with a vector column. gen_random_uuid() is
    # built into PG13+, so pgcrypto is not needed.
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table('voice_profiles',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('owner_id', sa.String(length=255), nullable=False),
    sa.Column('name', sa.String(length=255), nullable=False),
    sa.Column('language', sa.String(length=16), server_default='en', nullable=False),
    sa.Column('style', sa.String(length=64), nullable=True),
    sa.Column('provider', sa.String(length=32), nullable=False),
    sa.Column('provider_voice_id', sa.String(length=255), nullable=True),
    sa.Column('status', sa.String(length=32), server_default='pending_consent', nullable=False),
    sa.Column('version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('quality_score', sa.Float(), nullable=True),
    sa.Column('consent', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('embedding', pgvector.sqlalchemy.vector.VECTOR(dim=256), nullable=True),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("provider IN ('elevenlabs', 'cartesia', 'xtts', 'openvoice', 'other')", name=op.f('ck_voice_profiles_provider')),
    sa.CheckConstraint("status IN ('pending_consent', 'pending_verification', 'active', 'revoked')", name=op.f('ck_voice_profiles_status')),
    sa.CheckConstraint('version >= 1', name=op.f('ck_voice_profiles_version_positive')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_voice_profiles')),
    sa.UniqueConstraint('owner_id', 'name', 'version', name=op.f('uq_voice_profiles_owner_id_name_version'))
    )
    op.create_index(op.f('ix_voice_profiles_owner_id'), 'voice_profiles', ['owner_id'], unique=False)
    op.create_table('courses',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('slug', sa.String(length=255), nullable=False),
    sa.Column('title', sa.String(length=500), nullable=False),
    sa.Column('program_name', sa.String(length=255), nullable=False),
    sa.Column('level', sa.String(length=32), nullable=True),
    sa.Column('language', sa.String(length=16), server_default='en', nullable=False),
    sa.Column('status', sa.String(length=32), server_default='draft', nullable=False),
    sa.Column('voice_profile_id', sa.UUID(), nullable=True),
    sa.Column('course_json', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('draft', 'planning', 'generating', 'review', 'published', 'failed')", name=op.f('ck_courses_status')),
    sa.ForeignKeyConstraint(['voice_profile_id'], ['voice_profiles.id'], name=op.f('fk_courses_voice_profile_id_voice_profiles'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_courses')),
    sa.UniqueConstraint('slug', name=op.f('uq_courses_slug'))
    )
    op.create_index(op.f('ix_courses_voice_profile_id'), 'courses', ['voice_profile_id'], unique=False)
    op.create_table('documents',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('course_id', sa.UUID(), nullable=True),
    sa.Column('source_type', sa.String(length=32), nullable=False),
    sa.Column('source_uri', sa.Text(), nullable=True),
    sa.Column('title', sa.String(length=500), nullable=True),
    sa.Column('chunk_index', sa.Integer(), server_default='0', nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('metadata', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('embedding', pgvector.sqlalchemy.vector.VECTOR(dim=1536), nullable=True),
    sa.Column('content_hash', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('chunk_index >= 0', name=op.f('ck_documents_chunk_index_non_negative')),
    sa.ForeignKeyConstraint(['course_id'], ['courses.id'], name=op.f('fk_documents_course_id_courses'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_documents')),
    sa.UniqueConstraint('course_id', 'content_hash', name=op.f('uq_documents_course_id_content_hash'), postgresql_nulls_not_distinct=True)
    )
    op.create_index(op.f('ix_documents_course_id'), 'documents', ['course_id'], unique=False)
    op.create_index('ix_documents_embedding_hnsw', 'documents', ['embedding'], unique=False, postgresql_using='hnsw', postgresql_ops={'embedding': 'vector_cosine_ops'})
    op.create_index(op.f('ix_documents_source_type'), 'documents', ['source_type'], unique=False)
    op.create_table('generation_runs',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('course_id', sa.UUID(), nullable=True),
    sa.Column('program_name', sa.String(length=255), nullable=False),
    sa.Column('mode', sa.String(length=16), server_default='auto', nullable=False),
    sa.Column('phase', sa.String(length=32), server_default='understand', nullable=False),
    sa.Column('status', sa.String(length=16), server_default='queued', nullable=False),
    sa.Column('params', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('checkpoint', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('cost_usd', sa.Numeric(precision=12, scale=4), server_default=sa.text('0'), nullable=False),
    sa.Column('cost_cap_usd', sa.Numeric(precision=12, scale=4), nullable=True),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("mode IN ('auto', 'review', 'plan-only')", name=op.f('ck_generation_runs_mode')),
    sa.CheckConstraint("phase IN ('understand', 'scope_check', 'voice_check', 'spec', 'execute', 'verify', 'deliver')", name=op.f('ck_generation_runs_phase')),
    sa.CheckConstraint("status IN ('queued', 'running', 'paused', 'completed', 'failed', 'cancelled')", name=op.f('ck_generation_runs_status')),
    sa.CheckConstraint('cost_usd >= 0', name=op.f('ck_generation_runs_cost_non_negative')),
    sa.ForeignKeyConstraint(['course_id'], ['courses.id'], name=op.f('fk_generation_runs_course_id_courses'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_generation_runs'))
    )
    op.create_index(op.f('ix_generation_runs_course_id'), 'generation_runs', ['course_id'], unique=False)
    op.create_index(op.f('ix_generation_runs_status'), 'generation_runs', ['status'], unique=False)


def downgrade() -> None:
    # Reverse dependency order. The vector extension is intentionally kept.
    op.drop_index(op.f('ix_generation_runs_status'), table_name='generation_runs')
    op.drop_index(op.f('ix_generation_runs_course_id'), table_name='generation_runs')
    op.drop_table('generation_runs')
    op.drop_index(op.f('ix_documents_source_type'), table_name='documents')
    op.drop_index('ix_documents_embedding_hnsw', table_name='documents', postgresql_using='hnsw', postgresql_ops={'embedding': 'vector_cosine_ops'})
    op.drop_index(op.f('ix_documents_course_id'), table_name='documents')
    op.drop_table('documents')
    op.drop_index(op.f('ix_courses_voice_profile_id'), table_name='courses')
    op.drop_table('courses')
    op.drop_index(op.f('ix_voice_profiles_owner_id'), table_name='voice_profiles')
    op.drop_table('voice_profiles')
