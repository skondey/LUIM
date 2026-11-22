"""ORM table definitions (persistence only).

Pydantic domain models live in ``luim.models`` (task 3.1). These classes map
1:1 to database tables and stay focused on storage concerns.

Enumerated fields (status, mode, phase, ...) are plain ``VARCHAR`` columns with
named CHECK constraints. This keeps migrations simple: adding a value is a
constraint swap, not a Postgres ``ALTER TYPE``.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, INET, JSONB, TIMESTAMP, UUID
from sqlalchemy.orm import Mapped, mapped_column

from luim.db.base import Base
from luim.security.egress import (
    ASSISTANT_CONVERSATIONS,
    BRANDING_OVERRIDES,
    CONSENT_RECORDS,
    EMAIL_ADDRESSES,
    IP_ADDRESSES,
    LEARNING_RECORDS,
    NAMES,
    PAYMENT_PROVIDER_IDS,
    SUPPORT_MESSAGES,
    USER_BRAND_ASSETS,
    VOICE_EMBEDDINGS,
)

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


def _null_or_in(column: str, values: tuple[str, ...]) -> str:
    """``column IS NULL OR column IN (...)``: explicit about NULL being allowed."""
    return f"{column} IS NULL OR {_in(column, values)}"


def _pii(category: str) -> dict[str, str]:
    """Column ``info`` marking a PII column (ids from :mod:`luim.security.egress`).

    ``scripts/check_pii_inventory.py`` finds PII columns through this marker.
    """
    return {"pii": category}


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
    name: Mapped[str] = mapped_column(String(255), nullable=False, info=_pii(NAMES))
    language: Mapped[str] = mapped_column(String(16), nullable=False, server_default="en")
    style: Mapped[str | None] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_voice_id: Mapped[str | None] = mapped_column(String(255), info=_pii(VOICE_EMBEDDINGS))
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="pending_consent"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    quality_score: Mapped[float | None] = mapped_column(Float)
    # Consent snapshot: who / when / scope / expiry. A full consent audit table comes later.
    consent: Mapped[dict[str, Any] | None] = mapped_column(JSONB, info=_pii(CONSENT_RECORDS))
    # Plaintext speaker embedding. Still declared: the voice repository reads and
    # writes it until the Voice_Engine moves to ``embedding_ct`` (task 3.10).
    # Migration 0010 keeps the DB column unless every stored embedding already has
    # ciphertext, so this mapping stays valid on fresh and existing databases.
    embedding: Mapped[list[float] | None] = mapped_column(
        Vector(SPEAKER_EMBEDDING_DIM), info=_pii(VOICE_EMBEDDINGS)
    )
    # AES-256-GCM under the "voice" DEK, AAD voice_profiles.embedding_ct.<id> (Req 16.3).
    # Filled by ``luim security migrate-pii`` (task 3.9); migration 0010.
    embedding_ct: Mapped[bytes | None] = mapped_column(LargeBinary, info=_pii(VOICE_EMBEDDINGS))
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
    # Render_Branding_Snapshot (luim design Data Models, Req 27.1; migration 0012). NULL for runs
    # created before the migration: those render with the Default_Branding fields (Req 32.4).
    # Holds Org/Default product copy, colours, fonts and run-storage keys only, no user data.
    render_branding_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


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


# Learner, Author, Admin (Glossary). Same set as luim.accounts.role_migration.VALID_ROLES.
USER_ROLES = ("admin", "lecturer", "student")
USER_DELETION_STATES = ("pending", "completed")
AUTH_SESSION_KINDS = ("full", "mfa_enrolment")
AUTH_TOKEN_KINDS = ("verify", "reset")
# Video_Player speeds (Req 4.1); NUMERIC(3,2) literals.
PLAYBACK_SPEEDS = ("0.75", "1.00", "1.25")


class User(Base):
    """Account (task 28.2, migrations 0003 and 0005). ``voice_profiles.owner_id`` holds ``str(users.id)``.

    Migration 0005 adds the encrypted fields; migration 0011 drops the plaintext
    ``email`` column once ``luim security migrate-pii`` has filled
    ``email_ct`` / ``email_hmac`` for every row. The address is only stored
    encrypted: look accounts up by ``email_hmac`` and decrypt ``email_ct``.
    (``migrate_pii`` reads a still-present legacy column with its own
    lightweight table, not through this model.) ``role`` is NULL for an account
    with no role (Req 12.7): it reaches Public_Pages only.
    """

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(_null_or_in("role", USER_ROLES), name="role"),
        CheckConstraint(_null_or_in("deletion_state", USER_DELETION_STATES), name="deletion_state"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    # AES-256-GCM under the "email" DEK, AAD users.email_ct.<id> (luim.security.crypto).
    email_ct: Mapped[bytes | None] = mapped_column(LargeBinary, info=_pii(EMAIL_ADDRESSES))
    # blind_index(email): exact, case-insensitive lookup (Req 13.3).
    email_hmac: Mapped[str | None] = mapped_column(
        CHAR(64), unique=True, info=_pii(EMAIL_ADDRESSES)
    )
    display_name_ct: Mapped[bytes | None] = mapped_column(LargeBinary, info=_pii(NAMES))
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False, info={"pii": None})  # argon2id PHC string; credential, reviewed as not PII
    role: Mapped[str | None] = mapped_column(String(16), nullable=True, server_default="student")
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mfa_secret_ct: Mapped[bytes | None] = mapped_column(LargeBinary, info={"pii": None})  # TOTP secret, "mfa" DEK; credential, reviewed as not PII
    mfa_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    mfa_last_step: Mapped[int | None] = mapped_column(BigInteger)  # last accepted TOTP step
    # Bumped on every Security_Event; access tokens with an older epoch are rejected.
    security_epoch: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deletion_state: Mapped[str | None] = mapped_column(String(16))
    stripe_customer_ct: Mapped[bytes | None] = mapped_column(
        LargeBinary, info=_pii(PAYMENT_PROVIDER_IDS)
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


def _user_fk(*, index: bool = True, primary_key: bool = False) -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=index,
        primary_key=primary_key,
    )


class AuthSession(Base):
    """Server-side Session (Req 18.1). Holds no IP address (Req 15.7)."""

    __tablename__ = "auth_sessions"
    __table_args__ = (CheckConstraint(_in("kind", AUTH_SESSION_KINDS), name="kind"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    # Refresh-token family; reuse of a used token revokes every Session in it (Req 18.3).
    family_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="full")
    created_at: Mapped[datetime] = _created_at()
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoke_reason: Mapped[str | None] = mapped_column(String(64))
    device: Mapped[str | None] = mapped_column(String(80))  # browser + OS family
    # Country and city from an offline lookup at sign-in (Req 18.7); never the IP.
    approx_location: Mapped[str | None] = mapped_column(String(120), info=_pii(IP_ADDRESSES))


class RefreshToken(Base):
    """One refresh token of a Session; only SHA-256(token) is stored."""

    __tablename__ = "refresh_tokens"

    id: Mapped[uuid.UUID] = _uuid_pk()
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("auth_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False, unique=True, info={"pii": None})  # SHA-256 of a token; reviewed as not PII
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()


class AuthToken(Base):
    """Email verification / password reset token (Req 6); only SHA-256(token) is stored."""

    __tablename__ = "auth_tokens"
    __table_args__ = (CheckConstraint(_in("kind", AUTH_TOKEN_KINDS), name="kind"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False, unique=True, info={"pii": None})  # SHA-256 of a token; reviewed as not PII
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()


class MfaRecoveryCode(Base):
    """Single-use MFA recovery code, stored as an argon2 hash (Req 17.5)."""

    __tablename__ = "mfa_recovery_codes"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    code_hash: Mapped[str] = mapped_column(String(255), nullable=False)  # argon2id PHC string
    batch_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()


class LegalAcceptance(Base):
    """Accepted version of a legal document (Req 5.4, 22.4)."""

    __tablename__ = "legal_acceptances"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    doc_type: Mapped[str] = mapped_column(String(32), nullable=False)  # legal.documents key
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class UserPreference(Base):
    """Per-account preferences (Req 4.3). NULL playback_speed means 1x."""

    __tablename__ = "user_preferences"
    __table_args__ = (
        CheckConstraint(
            f"playback_speed IS NULL OR playback_speed IN ({', '.join(PLAYBACK_SPEEDS)})",
            name="playback_speed",
        ),
    )

    user_id: Mapped[uuid.UUID] = _user_fk(index=False, primary_key=True)
    playback_speed: Mapped[Decimal | None] = mapped_column(Numeric(3, 2))
    updated_at: Mapped[datetime] = _updated_at()


class JwtKey(Base):
    """JWT signing keyring (Req 16.6). ``key_ct`` is encrypted under the KEK; values are never logged."""

    __tablename__ = "jwt_keys"

    kid: Mapped[str] = mapped_column(String(64), primary_key=True)
    key_ct: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = _created_at()
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EncryptionKey(Base):
    """Per-category data key wrapped by the KEK (``luim.security.crypto.Envelope``)."""

    __tablename__ = "encryption_keys"

    category: Mapped[str] = mapped_column(String(32), primary_key=True)
    wrapped_dek: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    kek_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    created_at: Mapped[datetime] = _created_at()


# --- Audit_Log (Req 20.1, 20.2, 20.7, 22.3; migration 0006) -------------------

AUDIT_OUTCOMES = ("success", "failure")
# First entry chains to this fixed value (Req 20.2). Migration 0006 seeds
# audit_head and audit_anchor with (seq 0, AUDIT_GENESIS_HASH).
AUDIT_GENESIS_SEED = "ddi-ai-audit-genesis"
AUDIT_GENESIS_HASH = hashlib.sha256(AUDIT_GENESIS_SEED.encode("utf-8")).hexdigest()
# Transaction-local setting under which the audit_log trigger allows DELETE.
# Only the audit_purge() SECURITY DEFINER function sets it.
AUDIT_PURGE_SETTING = "ddi.audit_purge"


class AuditLogEntry(Base):
    """One Audit_Log entry: a link in the hash chain (Req 20.1, 20.2).

    ``hash = sha256(prev_hash || canonical_json(entry))`` is computed by
    ``luim.security.audit``. ``ts`` is part of the hashed content, so the
    caller supplies it (no server default). Database triggers (migration 0006):

    * INSERT must extend the chain: ``seq = audit_head.seq + 1`` and
      ``prev_hash = audit_head.hash``. Append one entry per statement while
      holding ``SELECT ... FROM audit_head FOR UPDATE``, then advance the head.
    * UPDATE and TRUNCATE are always rejected; DELETE only while
      ``ddi.audit_purge = on`` (set by ``audit_purge(before)``, Req 20.7, 22.2).

    Users are identified by id only, never by email (Req 20.4).
    """

    __tablename__ = "audit_log"
    __table_args__ = (
        CheckConstraint(_in("outcome", AUDIT_OUTCOMES), name="outcome"),
        CheckConstraint("seq >= 1", name="seq_positive"),
    )

    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    # UTC, millisecond precision (Req 20.1).
    ts: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True, precision=3), nullable=False, index=True
    )
    # User id, or a fixed anonymous marker for unauthenticated actions.
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    source_ip: Mapped[str | None] = mapped_column(INET, info=_pii(IP_ADDRESSES))
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    prev_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)


class AuditHead(Base):
    """Single row (id 1): seq and hash of the newest entry; genesis when empty.

    ``append`` locks it ``FOR UPDATE``, so sequence numbers are gap-free. A
    trigger only lets it advance by exactly one to an existing entry's hash.
    """

    __tablename__ = "audit_head"
    __table_args__ = (
        CheckConstraint("id = 1", name="single_row"),
        CheckConstraint("seq >= 0", name="seq_non_negative"),
    )

    id: Mapped[int] = mapped_column(
        SmallInteger, primary_key=True, autoincrement=False, server_default="1"
    )
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)


class AuditAnchor(Base):
    """Single row (id 1): seq and hash of the last purged entry (Req 22.3).

    Seq 0 / genesis until the first purge. Verification starts from here: the
    oldest remaining entry chains to ``hash``. Only ``audit_purge`` moves it,
    and only forward.
    """

    __tablename__ = "audit_anchor"
    __table_args__ = (
        CheckConstraint("id = 1", name="single_row"),
        CheckConstraint("seq >= 0", name="seq_non_negative"),
    )

    id: Mapped[int] = mapped_column(
        SmallInteger, primary_key=True, autoincrement=False, server_default="1"
    )
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)


# --- Billing (Req 8-11, 13.1; migration 0007) ---------------------------------

PLAN_TYPES = ("course", "subscription", "credit_pack")  # config billing.plans[].type
PURCHASE_STATUSES = ("pending", "paid", "failed", "expired", "cancelled", "refunded", "disputed")
# Same set as luim.access.model.SCOPE_KINDS.
ENTITLEMENT_SCOPE_KINDS = ("course", "all_catalogue", "program_builder")
ENTITLEMENT_SOURCES = ("purchase", "subscription", "admin_grant")
ENTITLEMENT_STATUSES = ("active", "expired", "revoked")
CREDIT_LEDGER_KINDS = ("grant", "reserve", "debit", "release", "reversal", "adjust")
# Ledger kinds that settle a reservation; they must name it in reservation_id.
CREDIT_SETTLING_KINDS = ("debit", "release")
# Transaction-local setting under which the credit_ledger trigger allows DELETE
# (account deletion, Req 21.2). UPDATE and TRUNCATE are always rejected.
LEDGER_ERASE_SETTING = "ddi.ledger_erase"
COURSE_LISTING_KINDS = ("catalogue", "custom")
PROGRAM_RUN_BILLING_STATES = ("reserved", "paused", "settled")
COST_USAGE_SCOPES = ("gen_user", "gen_platform", "asst_user", "asst_ip", "asst_platform")


class Purchase(Base):
    """One checkout (Req 8.5). Created ``pending`` before the Checkout Session.

    ``id`` is the Session's ``client_reference_id``, so ``checkout_session_id``
    is NULL until the provider returns it (and stays NULL if that fails, Req 8.9).
    ``user_id`` is ON DELETE RESTRICT: payment records outlive the account and are
    moved to ``pseudonym_financial`` by the deletion step first (Req 21.3).
    Provider ids are AES-256-GCM ciphertext under the "payment" DEK.
    """

    __tablename__ = "purchases"
    __table_args__ = (
        CheckConstraint(_in("plan_type", PLAN_TYPES), name="plan_type"),
        CheckConstraint(_in("status", PURCHASE_STATUSES), name="status"),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso4217"),
        CheckConstraint("credits_granted >= 0", name="credits_granted_non_negative"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    plan_id: Mapped[str] = mapped_column(String(255), nullable=False)
    plan_type: Mapped[str] = mapped_column(String(16), nullable=False)
    # Configured price in major units, exactly as charged (Req 8.3).
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    checkout_session_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    customer_ct: Mapped[bytes | None] = mapped_column(LargeBinary, info=_pii(PAYMENT_PROVIDER_IDS))
    subscription_ct: Mapped[bytes | None] = mapped_column(
        LargeBinary, info=_pii(PAYMENT_PROVIDER_IDS)
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    # Credits this purchase granted; a refund reverses these minus those already debited (Req 9.5).
    credits_granted: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class Subscription(Base):
    """Provider subscription state, looked up by the blind index of its id.

    Events older than ``last_event_created`` are marked processed without
    change (Req 9.7). ``status`` mirrors the provider's value, so no CHECK.
    """

    __tablename__ = "subscriptions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    # blind_index(subscription id); the id itself is purchases.subscription_ct.
    stripe_sub_hmac: Mapped[str] = mapped_column(
        CHAR(64), nullable=False, unique=True, info=_pii(PAYMENT_PROVIDER_IDS)
    )
    plan_id: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_at_period_end: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    last_event_created: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class Entitlement(Base):
    """Right to a Scope for a validity window (Req 7.2, 9.3-9.5, 13.1).

    Active means ``status = 'active' AND valid_from <= now AND (valid_until IS
    NULL OR now < valid_until)``; the Access_Gate checks the window itself, the
    30 s expiry job only flips ``status``. ``source_ref`` is the purchase or
    subscription id (NULL for admin grants).
    """

    __tablename__ = "entitlements"
    __table_args__ = (
        CheckConstraint(_in("scope_kind", ENTITLEMENT_SCOPE_KINDS), name="scope_kind"),
        CheckConstraint(_in("source", ENTITLEMENT_SOURCES), name="source"),
        CheckConstraint(_in("status", ENTITLEMENT_STATUSES), name="status"),
        # Mirrors luim.access.model.Scope: only course scopes carry a ref.
        CheckConstraint("(scope_kind = 'course') = (scope_ref IS NOT NULL)", name="scope_ref"),
        CheckConstraint("source = 'admin_grant' OR source_ref IS NOT NULL", name="source_ref"),
        CheckConstraint("valid_until IS NULL OR valid_until > valid_from", name="validity_window"),
        Index("ix_entitlements_user_id_status", "user_id", "status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk(index=False)  # leading column of the composite index
    scope_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    scope_ref: Mapped[str | None] = mapped_column(String(255))  # course slug
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    source_ref: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    valid_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class CreditAccount(Base):
    """Cached balance derived from ``credit_ledger`` (Req 11.2).

    Updated in the same transaction as every ledger insert; ``reserve`` locks the
    row ``FOR UPDATE``. May go negative after a reversal (Req 9.6).
    """

    __tablename__ = "credit_accounts"

    user_id: Mapped[uuid.UUID] = _user_fk(index=False, primary_key=True)
    available: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    updated_at: Mapped[datetime] = _updated_at()


class CreditLedgerEntry(Base):
    """Append-only Credit_Ledger row (Req 11.9, 13.1).

    Amounts are positive magnitudes except ``adjust``, which is signed. For a
    reservation r: ``active(r) = r.amount - sum(debit, release with reservation_id = r)``
    and ``available = grant + adjust - debit - reversal - sum(active(r))``.

    A trigger (migration 0007) rejects UPDATE and TRUNCATE, allows DELETE only
    while ``ddi.ledger_erase = on`` (account deletion), and on INSERT checks that
    ``reservation_id`` names a ``reserve`` row of the same user.
    ``purchase_id`` and ``run_id`` carry no foreign key: an ON DELETE action would
    have to update append-only rows.
    """

    __tablename__ = "credit_ledger"
    __table_args__ = (
        CheckConstraint(_in("kind", CREDIT_LEDGER_KINDS), name="kind"),
        CheckConstraint("amount <> 0", name="amount_non_zero"),
        CheckConstraint("kind = 'adjust' OR amount > 0", name="amount_sign"),
        CheckConstraint(
            f"({_in('kind', CREDIT_SETTLING_KINDS)}) = (reservation_id IS NOT NULL)",
            name="reservation_link",
        ),
        CheckConstraint("kind <> 'adjust' OR reason IS NOT NULL", name="adjust_reason"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = _user_fk()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reservation_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("credit_ledger.id"), index=True
    )
    purchase_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # User id of the Admin, or "system" for webhook / metering entries.
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(500))  # required for adjust (Req 13.1)
    created_at: Mapped[datetime] = _created_at()


class WebhookEvent(Base):
    """Received, verified provider event (Req 9.2, 28.4).

    Inserted ``ON CONFLICT (event_id) DO NOTHING``; ``processed_at`` is set in the
    processing transaction. Processed ids are kept at least 30 days.
    ``payload_ct`` is the encrypted raw event; besides provider ids it can hold the
    customer email and name Stripe collected on its hosted page.
    ``last_error`` holds the exception type and a PII-free message only.
    """

    __tablename__ = "webhook_events"
    __table_args__ = (CheckConstraint("attempts >= 0", name="attempts_non_negative"),)

    event_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    type: Mapped[str] = mapped_column(String(128), nullable=False)
    # Provider event timestamp (Req 9.7 ordering).
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    payload_ct: Mapped[bytes] = mapped_column(
        LargeBinary, nullable=False, info=_pii(PAYMENT_PROVIDER_IDS)
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)


class BillingReviewItem(Base):
    """Verified event that matched no user, Plan or purchase (Req 9.10).

    ``unmatched_ref`` is the Platform-side reference that failed to match (purchase,
    Plan or user id from the event metadata); provider ids appear only as their
    blind index. The event FK is RESTRICT, so the webhook retention purge must skip
    events with a review item instead of dropping it silently.
    """

    __tablename__ = "billing_review"

    id: Mapped[uuid.UUID] = _uuid_pk()
    event_id: Mapped[str] = mapped_column(
        String(255),
        ForeignKey("webhook_events.event_id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    unmatched_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CourseListing(Base):
    """Sale and ownership state of a course, keyed by course slug (Req 10.1, 11.7).

    A Catalogue course is listed when it is published, ``for_sale`` and a valid
    per-course Plan names the slug. Custom_Courses have an owner and are never for
    sale. No FK to ``courses``: course content also lives in storage by slug.
    """

    __tablename__ = "course_listings"
    __table_args__ = (
        CheckConstraint(_in("kind", COURSE_LISTING_KINDS), name="kind"),
        CheckConstraint("(kind = 'custom') = (owner_user_id IS NOT NULL)", name="owner"),
        CheckConstraint("kind = 'catalogue' OR NOT for_sale", name="custom_not_for_sale"),
    )

    slug: Mapped[str] = mapped_column(String(255), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    for_sale: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # Lesson ids open to everyone (Preview_Lessons).
    preview_lessons: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    updated_by: Mapped[str | None] = mapped_column(String(64))  # Admin user id or "system"
    updated_at: Mapped[datetime] = _updated_at()


class ProgramRunBilling(Base):
    """Credit reservations and metered cost of one Program_Builder run (Req 11.2-11.5)."""

    __tablename__ = "program_runs_billing"
    __table_args__ = (
        CheckConstraint(_in("state", PROGRAM_RUN_BILLING_STATES), name="state"),
        CheckConstraint("estimate_usd >= 0", name="estimate_non_negative"),
        CheckConstraint("actual_usd >= 0", name="actual_non_negative"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("generation_runs.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = _user_fk()
    # credit_ledger ids of the initial and any approved additional reservations.
    reservation_ids: Mapped[list[int]] = mapped_column(
        ARRAY(BigInteger), nullable=False, server_default=text("'{}'::bigint[]")
    )
    estimate_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    actual_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 6), nullable=False, server_default=text("0")
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="reserved")
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class CostUsage(Base):
    """USD spend per scope and period, for the monthly caps and alerts (Req 11.6, 27).

    ``scope_id`` is a user id, ``platform``, or for ``asst_ip`` the blind index of
    the client IP (never the address itself). ``period`` is ``YYYY-MM`` (UTC
    calendar month) or ``YYYY-MM-DD``. ``alerted_80`` / ``alerted_100`` make the
    80% and 100% cap alerts fire once per period.
    """

    __tablename__ = "cost_usage"
    __table_args__ = (
        CheckConstraint(_in("scope", COST_USAGE_SCOPES), name="scope"),
        CheckConstraint(r"period ~ '^[0-9]{4}-[0-9]{2}(-[0-9]{2})?$'", name="period_format"),
        CheckConstraint("usd >= 0", name="usd_non_negative"),
    )

    scope: Mapped[str] = mapped_column(String(16), primary_key=True)
    scope_id: Mapped[str] = mapped_column(String(128), primary_key=True, info=_pii(IP_ADDRESSES))
    period: Mapped[str] = mapped_column(String(10), primary_key=True)
    usd: Mapped[Decimal] = mapped_column(Numeric(14, 6), nullable=False, server_default=text("0"))
    alerted_80: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    alerted_100: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    updated_at: Mapped[datetime] = _updated_at()


# --- Privacy (Req 21; migration 0008) -----------------------------------------

PRIVACY_REQUEST_KINDS = ("export", "deletion")
PRIVACY_REQUEST_STATUSES = ("pending", "in_progress", "completed", "failed")
# At most one request of each kind per user may be in these states (Req 21.6).
PRIVACY_REQUEST_OPEN_STATUSES = ("pending", "in_progress")
# Account deletion steps, in execution order (design "Deletion").
DELETION_STEPS = (
    "cancel_subscriptions",
    "delete_voice_provider",
    "delete_media",
    "delete_rows",
    "pseudonymise_financial",
    "confirm_email",
    "erase_email",
)
DELETION_STEP_STATUSES = ("pending", "in_progress", "succeeded", "failed")


class PrivacyRequest(Base):
    """Data export or account deletion request (Req 21.1, 21.2, 21.6).

    A partial unique index allows one open (pending / in progress) request per
    user and kind, so a second export is refused while one is running.
    ``file_key`` is the storage key of the encrypted export archive
    (``storage/private/exports/{id}.zip.enc``); the download window is 7 days
    from ``completed_at`` (Req 21.7) and the purge job clears the key.
    Rows go with the ``users`` row (CASCADE); the Audit_Log keeps the record.
    """

    __tablename__ = "privacy_requests"
    __table_args__ = (
        CheckConstraint(_in("kind", PRIVACY_REQUEST_KINDS), name="kind"),
        CheckConstraint(_in("status", PRIVACY_REQUEST_STATUSES), name="status"),
        CheckConstraint("kind = 'export' OR file_key IS NULL", name="file_key_export_only"),
        CheckConstraint("status <> 'completed' OR completed_at IS NOT NULL", name="completed_at"),
        Index(
            "uq_privacy_requests_user_id_kind_open",
            "user_id",
            "kind",
            unique=True,
            postgresql_where=text(_in("status", PRIVACY_REQUEST_OPEN_STATUSES)),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    file_key: Mapped[str | None] = mapped_column(String(255))
    updated_at: Mapped[datetime] = _updated_at()


class DeletionStep(Base):
    """One step of an account deletion (Req 21.2, 21.4, 21.5).

    Failed external steps are retried with backoff, at least every 24 h
    (``next_attempt_at``); ``last_alert_at`` drives the daily Admin alert while a
    step stays incomplete. ``last_error`` holds the exception type and a PII-free
    message only. For ``confirm_email``, ``attempts`` counts deliveries (max 3).
    """

    __tablename__ = "deletion_steps"
    __table_args__ = (
        CheckConstraint(_in("step", DELETION_STEPS), name="step"),
        CheckConstraint(_in("status", DELETION_STEP_STATUSES), name="status"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
    )

    request_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("privacy_requests.id", ondelete="CASCADE"),
        primary_key=True,
    )
    step: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    last_error: Mapped[str | None] = mapped_column(Text)
    last_alert_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = _updated_at()


class PseudonymFinancialRecord(Base):
    """Payment / refund record kept after account deletion (Req 21.3, 22.3).

    The ``pseudonymise_financial`` step copies each ``purchases`` row here and
    deletes the original (``purchases.user_id`` is RESTRICT). ``pseudonym_id`` is
    random per deleted account and is stored nowhere else. No user id, purchase
    id, Checkout Session id or provider id is copied: each of those maps back to
    the account or to the email held by the Payment_Provider. The retention
    purge deletes rows once ``status_changed_at`` is older than
    ``retention.financial_records``.
    """

    __tablename__ = "pseudonym_financial"
    __table_args__ = (
        CheckConstraint(_in("plan_type", PLAN_TYPES), name="plan_type"),
        CheckConstraint(_in("status", PURCHASE_STATUSES), name="status"),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso4217"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    pseudonym_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    plan_id: Mapped[str] = mapped_column(String(255), nullable=False)
    plan_type: Mapped[str] = mapped_column(String(16), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # purchases.created_at / purchases.updated_at (payment, then refund or dispute).
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    moved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


# --- Assistant and operations (Req 23, 27, 28; migration 0009) ----------------

ASSISTANT_MESSAGE_ROLES = ("user", "assistant")
CAP_SCOPES = ("per_user", "per_ip", "platform")


class AssistantConversation(Base):
    """Assistant conversation of a signed-in user or an anonymous visitor (Req 27.6).

    Exactly one owner: ``user_id``, or ``anon_key`` = SHA-256 of the random
    conversation token held by the anonymous browser (never the IP address).
    The retention purge deletes conversations whose ``last_message_at`` is older
    than ``retention.assistant_conversations``.
    """

    __tablename__ = "assistant_conversations"
    __table_args__ = (
        CheckConstraint("(user_id IS NULL) <> (anon_key IS NULL)", name="owner"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    anon_key: Mapped[str | None] = mapped_column(
        CHAR(64), index=True, info=_pii(ASSISTANT_CONVERSATIONS)
    )
    created_at: Mapped[datetime] = _created_at()
    last_message_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )


class AssistantMessage(Base):
    """One message of a conversation (Req 27.4, 27.5).

    ``content_ct`` is AES-256-GCM ciphertext of the redacted text (user) or the
    canonical printed Assistant_Response (assistant); the unmasked message is
    never stored. ``cost_usd`` is the LLM cost of an assistant reply; NULL for
    user messages and failed replies (Req 27.9).
    """

    __tablename__ = "assistant_messages"
    __table_args__ = (
        CheckConstraint(_in("role", ASSISTANT_MESSAGE_ROLES), name="role"),
        CheckConstraint("cost_usd IS NULL OR cost_usd >= 0", name="cost_non_negative"),
        CheckConstraint("role = 'assistant' OR cost_usd IS NULL", name="cost_assistant_only"),
        Index("ix_assistant_messages_conversation_id_created_at", "conversation_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("assistant_conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content_ct: Mapped[bytes] = mapped_column(
        LargeBinary, nullable=False, info=_pii(ASSISTANT_CONVERSATIONS)
    )
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    created_at: Mapped[datetime] = _created_at()


class SupportRequest(Base):
    """Support_Handoff form submission (Req 27.7, 27.8).

    The transcript (redacted, encrypted) is stored only when the consent box was
    ticked at submission; a CHECK enforces it. ``user_id`` is NULL for anonymous
    visitors.
    """

    __tablename__ = "support_requests"
    __table_args__ = (
        CheckConstraint("transcript_ct IS NULL OR transcript_consent", name="transcript_requires_consent"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    contact_email_ct: Mapped[bytes] = mapped_column(
        LargeBinary, nullable=False, info=_pii(EMAIL_ADDRESSES)
    )
    message_ct: Mapped[bytes] = mapped_column(
        LargeBinary, nullable=False, info=_pii(SUPPORT_MESSAGES)
    )
    transcript_consent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), info=_pii(CONSENT_RECORDS)
    )
    transcript_ct: Mapped[bytes | None] = mapped_column(
        LargeBinary, info=_pii(ASSISTANT_CONVERSATIONS)
    )
    created_at: Mapped[datetime] = _created_at()


class AdminAlert(Base):
    """Admin_Console notification for anomalies, cap thresholds and failures (Req 23.1, 23.9, 28.6).

    ``payload`` identifies users by id only and holds no other PII or secrets.
    The alert stays visible until acknowledged; ``email_attempts`` counts
    delivery attempts (each failure is also audited).
    """

    __tablename__ = "admin_alerts"
    __table_args__ = (
        CheckConstraint("email_attempts >= 0", name="email_attempts_non_negative"),
        CheckConstraint(
            "(acknowledged_at IS NULL) = (acknowledged_by IS NULL)", name="acknowledged_pair"
        ),
        Index(
            "ix_admin_alerts_unacknowledged",
            "created_at",
            postgresql_where=text("acknowledged_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(String(64), nullable=False)  # anomaly type, cap_80, ...
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = _created_at()
    email_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    email_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_by: Mapped[str | None] = mapped_column(String(64))  # Admin user id


class CapChange(Base):
    """Admin change of a configured cost cap (Req 28.12); also written to the Audit_Log.

    ``cap_name`` is the config key (e.g. ``billing.monthly_caps_usd.per_user``).
    ``previous_usd`` is NULL when the cap had no value. Values use the cap range
    0.00..100000.00 USD.
    """

    __tablename__ = "cap_changes"
    __table_args__ = (
        CheckConstraint(_in("cap_scope", CAP_SCOPES), name="cap_scope"),
        CheckConstraint("new_usd >= 0 AND new_usd <= 100000", name="new_usd_range"),
        CheckConstraint(
            "previous_usd IS NULL OR (previous_usd >= 0 AND previous_usd <= 100000)",
            name="previous_usd_range",
        ),
        CheckConstraint("length(btrim(reason)) > 0", name="reason_not_blank"),
        Index("ix_cap_changes_cap_name_changed_at", "cap_name", "changed_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)  # Admin user id
    cap_name: Mapped[str] = mapped_column(String(128), nullable=False)
    cap_scope: Mapped[str] = mapped_column(String(16), nullable=False)
    previous_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    new_usd: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


# --- Branding (luim-rebrand-and-custom-branding Part A and C; migration 0012) ---

# Same sets as luim.branding.assets.ROLES / FORMATS and the validate.OwnerKind literal.
BRAND_ASSET_OWNER_KINDS = ("org", "user")
BRAND_ASSET_ROLES = ("logo", "brand_mark", "hero_art")
BRAND_ASSET_FORMATS = ("png", "jpeg", "webp")
BRAND_ASSET_MAX_PX = 4096
# The single Org_Branding row (seeded by migration 0012 with no field set, version 0).
ORG_BRANDING_ROW_ID = 1


class OrgBranding(Base):
    """The organisation-wide branding: one row, id 1 (Req 21, 24.3).

    ``values`` holds only the set Branding_Fields, keyed by field name, in the shapes of
    ``config/branding/default.json``; Brand_Asset references are ``{"asset_id": "<uuid>"}``.
    A missing key is unset, ``""`` and ``[]`` are set values (Req 21.11). ``version`` goes up
    by exactly 1 per saved write or reset; writes are compare-and-set on it
    (``UPDATE ... WHERE id = 1 AND version = :expected``, Req 24.7).
    """

    __tablename__ = "org_branding"
    __table_args__ = (
        CheckConstraint("id = 1", name="single_row"),
        CheckConstraint("jsonb_typeof(locked_fields) = 'array'", name="locked_fields_array"),
        CheckConstraint("version >= 0", name="version_non_negative"),
    )

    id: Mapped[int] = mapped_column(
        SmallInteger, primary_key=True, autoincrement=False, server_default=str(ORG_BRANDING_ROW_ID)
    )
    # Always quoted: VALUES is an SQL keyword (allowed as a Postgres column name, but quoting
    # keeps every generated statement unambiguous).
    values: Mapped[dict[str, Any]] = mapped_column(
        "values", JSONB, nullable=False, server_default=text("'{}'::jsonb"), quote=True
    )
    locked_fields: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserBrandingOverride(Base):
    """A user's User_Branding_Override (Req 21.2-21.5, 24.4). At most one row per user.

    Same ``values`` shape as :class:`OrgBranding`, without Org-only fields or
    ``locked_fields``. Not field-encrypted (design Data Models): cosmetic settings read on
    every effective-branding request, readable only by their owner. The first write is
    ``INSERT ... ON CONFLICT (user_id) DO NOTHING`` followed by the compare-and-set UPDATE.
    ``values`` is personal data of category ``branding_overrides`` (PII_Inventory, Req 24.12).
    """

    __tablename__ = "user_branding_override"
    __table_args__ = (CheckConstraint("version >= 0", name="version_non_negative"),)

    user_id: Mapped[uuid.UUID] = _user_fk(index=False, primary_key=True)
    values: Mapped[dict[str, Any]] = mapped_column(
        "values",
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
        quote=True,
        info=_pii(BRANDING_OVERRIDES),
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BrandAsset(Base):
    """An uploaded, re-encoded Logo, Brand_Mark or Hero_Art (Req 23; design Part C).

    The file lives at ``storage_key`` (``branding/assets/<uuid4>.<ext>``) in private file
    storage. Org assets have no owner user; user assets belong to one user and go with the
    account (CASCADE). Logos carry their representative colour and opaque flag (decision ac).
    Rows that no stored branding value references are removed by the hourly GC job, file
    first (Req 23.7). Rows (and files) of ``owner_kind = 'user'`` are personal data of category
    ``user_brand_assets``; the marker sits on ``storage_key``, which names the file (Req 24.12).
    Org rows share the columns and are not personal data.
    """

    __tablename__ = "brand_assets"
    __table_args__ = (
        CheckConstraint(_in("owner_kind", BRAND_ASSET_OWNER_KINDS), name="owner_kind"),
        CheckConstraint(_in("role", BRAND_ASSET_ROLES), name="role"),
        CheckConstraint(_in("format", BRAND_ASSET_FORMATS), name="format"),
        CheckConstraint("rep_color IS NULL OR rep_color ~ '^#[0-9a-f]{6}$'", name="rep_color"),
        CheckConstraint("(role = 'logo') = (rep_color IS NOT NULL)", name="logo_rep_color"),
        CheckConstraint(f"width BETWEEN 1 AND {BRAND_ASSET_MAX_PX}", name="width"),
        CheckConstraint(f"height BETWEEN 1 AND {BRAND_ASSET_MAX_PX}", name="height"),
        CheckConstraint("byte_size > 0", name="byte_size_positive"),
        CheckConstraint("(owner_kind = 'user') = (owner_user_id IS NOT NULL)", name="owner_user"),
    )

    # No server default: the id is generated by the upload pipeline and names the file.
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    owner_kind: Mapped[str] = mapped_column(String(8), nullable=False)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    format: Mapped[str] = mapped_column(String(8), nullable=False)
    rep_color: Mapped[str | None] = mapped_column(CHAR(7))
    opaque: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    storage_key: Mapped[str] = mapped_column(
        String(255), nullable=False, unique=True, info=_pii(USER_BRAND_ASSETS)
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )


# --- Learning records (luim-rebrand-and-custom-branding Part E; migration 0012) -----

LEARNING_EVENT_KINDS = ("lesson_completed", "lab_passed", "quiz_submitted")
# The slug rule of courses.slug. No foreign key to courses: courses also live in file storage,
# and progress is computed against the current lesson set (Req 15.7).
COURSE_SLUG_CHECK = r"course_slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'"
WEEKLY_GOAL_MIN = 1
WEEKLY_GOAL_MAX = 7


def _course_slug(*, primary_key: bool = False) -> Mapped[str]:
    """``course_slug`` of a learning record; personal data of category ``learning_records``."""
    return mapped_column(
        String(255), nullable=False, primary_key=primary_key, info=_pii(LEARNING_RECORDS)
    )


class LessonCompletion(Base):
    """One completed lesson of a user (Lesson_Completion, Req 15.4-15.8).

    Written once: ``INSERT ... ON CONFLICT DO NOTHING RETURNING completed_at``. Rows go with the
    account (CASCADE) and with the data-subject deletion (Req 15.9).
    """

    __tablename__ = "lesson_completions"
    __table_args__ = (CheckConstraint(COURSE_SLUG_CHECK, name="course_slug"),)

    user_id: Mapped[uuid.UUID] = _user_fk(index=False, primary_key=True)
    course_slug: Mapped[str] = _course_slug(primary_key=True)
    lesson_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    completed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class LearningEvent(Base):
    """One Learning_Event (lesson completed, lab passed, quiz submitted; Req 10.1-10.4).

    Learning_Days and the Learning_Streak are derived from ``occurred_at``. The id is
    ``GENERATED ALWAYS AS IDENTITY``: the store never supplies it.
    """

    __tablename__ = "learning_events"
    __table_args__ = (
        CheckConstraint(_in("kind", LEARNING_EVENT_KINDS), name="kind"),
        CheckConstraint(COURSE_SLUG_CHECK, name="course_slug"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = _user_fk(index=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    course_slug: Mapped[str] = _course_slug()
    lesson_id: Mapped[str | None] = mapped_column(String(32))
    season: Mapped[int | None] = mapped_column(SmallInteger)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


# Newest-first scans per user and per user and course (streak, recent activity).
Index(
    "ix_learning_events_user_id_occurred_at",
    LearningEvent.user_id,
    LearningEvent.occurred_at.desc(),
)
Index(
    "ix_learning_events_user_id_course_slug_occurred_at",
    LearningEvent.user_id,
    LearningEvent.course_slug,
    LearningEvent.occurred_at.desc(),
)


class SavedCourse(Base):
    """One entry of a user's Saved_List (Req 12.7, 12.8): set semantics through the primary key."""

    __tablename__ = "saved_courses"
    __table_args__ = (CheckConstraint(COURSE_SLUG_CHECK, name="course_slug"),)

    user_id: Mapped[uuid.UUID] = _user_fk(index=False, primary_key=True)
    course_slug: Mapped[str] = _course_slug(primary_key=True)
    saved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class LearnerGoal(Base):
    """A user's Weekly_Goal and Milestone_Text (Req 10.5-10.11). At most one row per user.

    NULL ``weekly_goal`` means the default of 7; NULL ``milestone_text_ct`` means the
    Default_Branding ``milestone_default`` (Req 10.10). ``milestone_text_ct`` is AES-256-GCM
    under the ``profile`` DEK with AAD ``learner_goals.milestone_text_ct.<user_id>``.
    """

    __tablename__ = "learner_goals"
    __table_args__ = (
        CheckConstraint(
            f"weekly_goal BETWEEN {WEEKLY_GOAL_MIN} AND {WEEKLY_GOAL_MAX}", name="weekly_goal_range"
        ),
    )

    user_id: Mapped[uuid.UUID] = _user_fk(index=False, primary_key=True)
    weekly_goal: Mapped[int | None] = mapped_column(SmallInteger, info=_pii(LEARNING_RECORDS))
    milestone_text_ct: Mapped[bytes | None] = mapped_column(
        LargeBinary, info=_pii(LEARNING_RECORDS)
    )
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CourseCompletion(Base):
    """The date a user first reached 100 % of a course (Certificate completion date, Req 17.1-17.3).

    ``completed_on`` is the completion date in the user's time zone at that moment; written
    once (``ON CONFLICT DO NOTHING``), so later lesson-set changes do not move it.
    """

    __tablename__ = "course_completions"
    __table_args__ = (CheckConstraint(COURSE_SLUG_CHECK, name="course_slug"),)

    user_id: Mapped[uuid.UUID] = _user_fk(index=False, primary_key=True)
    course_slug: Mapped[str] = _course_slug(primary_key=True)
    completed_on: Mapped[date] = mapped_column(Date, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


# --- Practice exam runs (luim-advisor-and-course-creation, Data Models; migration 0013) ----

PRACTICE_EXAM_RUN_STATUSES = ("open", "submitted", "void")


class PracticeExamRun(Base):
    """One Exam_Run of a Practice_Exam (Req 12.1-12.10, 15.1-15.6).

    Stores question ids, composition, start time and the score only. It holds no question text,
    no Answer_Key and no answer, and no time limit. ``question_ids`` is ``kept_question_ids``
    followed by ``new_question_ids``, in presented order. ``previous_run_id`` is NULL for a first
    run. ``status`` moves from ``open`` to ``submitted`` (the one accepted submission) or ``void``
    (a stored id is missing from the banks).
    """

    __tablename__ = "practice_exam_runs"
    __table_args__ = (
        CheckConstraint(_in("status", PRACTICE_EXAM_RUN_STATUSES), name="status"),
        # Leading user_id and course_slug serve the previous-run and seen-question lookups (Req 15.1).
        Index(
            "ix_practice_exam_runs_user_id_course_slug_started_at",
            "user_id",
            "course_slug",
            "started_at",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk(index=False)  # leading column of the composite index
    course_slug: Mapped[str] = _course_slug()  # personal data of category learning_records
    question_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    kept_question_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    new_question_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    previous_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("practice_exam_runs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    count: Mapped[int] = mapped_column(Integer, nullable=False)
    pass_mark: Mapped[float] = mapped_column(Float, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    earned: Mapped[float | None] = mapped_column(Float)
    total: Mapped[float | None] = mapped_column(Float)
    passed: Mapped[bool | None] = mapped_column(Boolean)
    # Per-question results of a timely submission: question_id, answered, correct, earned, points only.
    results: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, nullable=True)
