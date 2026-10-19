"""ORM table definitions (persistence only).

Pydantic domain models live in ``ddi_ai.models`` (task 3.1). These classes map
1:1 to database tables and stay focused on storage concerns.

Enumerated fields (status, mode, phase, ...) are plain ``VARCHAR`` columns with
named CHECK constraints. This keeps migrations simple: adding a value is a
constraint swap, not a Postgres ``ALTER TYPE``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from ddi_ai.db.base import Base

# --- Allowed values for enumerated columns -----------------------------------

COURSE_STATUSES = ("draft", "planning", "generating", "review", "published", "failed")
VOICE_PROFILE_STATUSES = ("pending_consent", "pending_verification", "active", "revoked")
VOICE_PROVIDERS = ("elevenlabs", "cartesia", "xtts", "openvoice", "other")
RUN_MODES = ("auto", "review", "plan-only")
RUN_PHASES = ("understand", "scope_check", "voice_check", "spec", "execute", "verify", "deliver")
RUN_STATUSES = ("queued", "running", "paused", "completed", "failed", "cancelled")

# Vector dimensions.
# Speaker embeddings: 256 covers common speaker-verification encoders
# (e.g. Resemblyzer d-vectors). Change via a migration if the encoder changes.
SPEAKER_EMBEDDING_DIM = 256
# Text embeddings: OpenAI text-embedding-3-small produces 1536-d vectors (task 23.1).
TEXT_EMBEDDING_DIM = 1536


def _in(column: str, values: tuple[str, ...]) -> str:
    """Build a SQL ``column IN (...)`` expression for a CHECK constraint."""
    quoted = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({quoted})"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),  # built into PG13+, no pgcrypto needed
    )


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def _updated_at() -> Mapped[datetime]:
    # server_default for inserts; onupdate is applied by the ORM on UPDATE.
    return mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class VoiceProfile(Base):
    __tablename__ = "voice_profiles"
    __table_args__ = (
        UniqueConstraint("owner_id", "name", "version"),
        CheckConstraint(_in("status", VOICE_PROFILE_STATUSES), name="status"),
        CheckConstraint(_in("provider", VOICE_PROVIDERS), name="provider"),
        CheckConstraint("version >= 1", name="version_positive"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)  # auth comes later
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    language: Mapped[str] = mapped_column(String(16), nullable=False, server_default="en")
    style: Mapped[str | None] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_voice_id: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="pending_consent"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    quality_score: Mapped[float | None] = mapped_column(Float)
    # Consent snapshot: who / when / scope / expiry. A full consent audit table comes later.
    consent: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(SPEAKER_EMBEDDING_DIM))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class VoiceVerificationChallenge(Base):
    """Live-verification phrase for a voice profile (Req 11.2, migration 0004).

    Short-lived (``voice.verification.challenge_ttl_seconds``), limited attempts,
    single use. Rows go away with their profile (ON DELETE CASCADE) and on revoke.
    """

    __tablename__ = "voice_verification_challenges"
    __table_args__ = (CheckConstraint("attempts >= 0", name="attempts_non_negative"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("voice_profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    phrase: Mapped[str] = mapped_column(Text, nullable=False)  # WER reference; shown to the speaker
    phrase_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = _created_at()


class Course(Base):
    __tablename__ = "courses"
    __table_args__ = (CheckConstraint(_in("status", COURSE_STATUSES), name="status"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    slug: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    program_name: Mapped[str] = mapped_column(String(255), nullable=False)
    level: Mapped[str | None] = mapped_column(String(32))
    language: Mapped[str] = mapped_column(String(16), nullable=False, server_default="en")
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="draft")
    voice_profile_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("voice_profiles.id", ondelete="SET NULL"), index=True
    )
    # Full Course -> Seasons -> Lessons tree.
    course_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class GenerationRun(Base):
    __tablename__ = "generation_runs"
    __table_args__ = (
        CheckConstraint(_in("mode", RUN_MODES), name="mode"),
        CheckConstraint(_in("phase", RUN_PHASES), name="phase"),
        CheckConstraint(_in("status", RUN_STATUSES), name="status"),
        CheckConstraint("cost_usd >= 0", name="cost_non_negative"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    # Nullable: a run can exist before its course row is created.
    course_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("courses.id", ondelete="CASCADE"), index=True
    )
    program_name: Mapped[str] = mapped_column(String(255), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="auto")
    phase: Mapped[str] = mapped_column(String(32), nullable=False, server_default="understand")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="queued", index=True
    )
    params: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    checkpoint: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Append-only run log (LogEntry dicts), added in migration 0002.
    logs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    error: Mapped[str | None] = mapped_column(Text)
    cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 4), nullable=False, server_default=text("0")
    )
    cost_cap_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class Document(Base):
    """A RAG chunk: one embedded segment of a research doc, script, transcript, etc."""

    __tablename__ = "documents"
    __table_args__ = (
        # Dedupe rule: identical content is stored once per course (or once
        # globally when course_id is NULL; NULLS NOT DISTINCT needs PG15+).
        UniqueConstraint(
            "course_id", "content_hash", postgresql_nulls_not_distinct=True
        ),
        CheckConstraint("chunk_index >= 0", name="chunk_index_non_negative"),
        Index(
            "ix_documents_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    course_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("courses.id", ondelete="CASCADE"), index=True
    )
    # research / script / transcript / notes / ... (open-ended, so no CHECK)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    source_uri: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(String(500))
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # "metadata" is reserved on Declarative classes, so the attribute is `meta`.
    meta: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    embedding: Mapped[list[float] | None] = mapped_column(Vector(TEXT_EMBEDDING_DIM))
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)  # sha256 hex
    created_at: Mapped[datetime] = _created_at()


USER_ROLES = ("admin", "lecturer", "student")


class User(Base):
    """API account (task 28.2, migration 0003). ``voice_profiles.owner_id`` holds ``str(users.id)``."""

    __tablename__ = "users"
    __table_args__ = (CheckConstraint(_in("role", USER_ROLES), name="role"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    # Stored lower-cased by the API; unique case-insensitively in practice.
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)  # argon2id PHC string
    role: Mapped[str] = mapped_column(String(16), nullable=False, server_default="student")
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()
