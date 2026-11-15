"""Data-subject export (paid-access task 13.2; Req 21.1, 21.6, 21.7).

Flow
    1. :meth:`ExportService.request` (called by ``POST /api/privacy/exports``,
       task 13.7, after :func:`ddi_ai.privacy.reauth.require_recent_reauth`)
       creates a ``privacy_requests`` row (kind ``export``, status ``pending``).
       A second export is refused with :class:`ExportInProgress` while the
       user's previous one is pending or in progress (Req 21.6); the partial
       unique index ``uq_privacy_requests_user_id_kind_open`` (migration 0008)
       enforces the same rule in PostgreSQL. The request is audited, counted by
       :meth:`ddi_ai.security.anomaly.AnomalyDetector.record_data_export` when a
       detector is given, and queued (:class:`ExportQueue`).
    2. :meth:`ExportService.run` (Celery task :data:`BUILD_TASK_NAME`) claims the
       request (pending -> in_progress, so a duplicate delivery does nothing),
       collects that one user's rows through :class:`ExportDataSource`, decrypts
       the Envelope-encrypted fields, and writes a ZIP with one JSON file per
       Req 21.1 category (:data:`ARCHIVE_FILES`) plus ``manifest.json`` and
       ``categories.json`` (PII categories of :mod:`ddi_ai.security.egress` with
       purpose and retention from ``docs/privacy/pii_inventory.yaml``). Voice
       recordings are added under ``voice_recordings/`` when a recording reader
       (:class:`~ddi_ai.voice_engine.encryption.VoiceVault`) is given.
       ``learning.json`` (Lesson_Completions with times, Learning_Events, completion dates,
       Saved_List, Weekly_Goal and the decrypted Milestone_Text) and ``branding.json`` (the
       stored User_Branding_Override and the user's Brand_Asset rows) cover the
       luim-rebrand-and-custom-branding data; the user's Brand_Asset files are added under
       ``brand_assets/`` (Req 15.9, 17.8, 24.12). ``practice_exam_runs.json`` holds the user's
       Exam_Runs (ids, composition, timings, status, score and per-question results; the table holds no answers).
    3. The ZIP is encrypted with the Envelope ``export`` data key, AAD
       :func:`export_aad`, and stored at :func:`export_file_key` =
       ``private/exports/{id}.zip.enc`` (``storage/private/exports/...`` on disk;
       location ``store_privacy_exports`` in :mod:`ddi_ai.security.locations`).
       Nothing is written in plaintext.
    4. The request becomes ``completed`` and the notice ``export_ready`` is
       mailed. It holds no PII other than the recipient address: app name,
       privacy settings link, window length and expiry date only (Req 21.7).
       A failed delivery is audited and retried by :data:`NOTICE_TASK_NAME`.
    5. :meth:`ExportService.download` returns the decrypted ZIP to the owner
       only, for :data:`DOWNLOAD_WINDOW` (7 days) after ``completed_at``.
       :meth:`ExportService.purge_expired` deletes files whose window has ended
       (scheduled by task 13.8).

What the archive leaves out (Req 21.1)
    Password hashes, MFA secrets, recovery-code hashes, blind indexes, token
    hashes, ``security_epoch``, speaker embeddings, Platform secrets and every
    other user's data. Audit_Log entries written by someone else (an Admin,
    the system) show only time, action, outcome and ``actor: other|system``:
    no other user's id, IP address or details; an Admin's id on a Credit_Ledger
    entry is shown as ``admin``. A field that does not decrypt
    is exported as ``null`` and counted in ``manifest.json``
    (``unavailable_fields``); it never stops the export.

Every step writes an Audit_Log entry (``privacy.export_*``) with ids and
counts only, never an email address or exported content.
"""

from __future__ import annotations

import asyncio
import copy
import io
import ipaddress
import json
import logging
import threading
import uuid
import zipfile
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from ddi_ai.compat.legacy_names import EXPORT_ARCHIVE_FORMAT
from ddi_ai.config.schema import DEFAULT_APP_NAME
from ddi_ai.security.audit import ANONYMOUS_ACTOR, AuditEntry
from ddi_ai.security.crypto import DecryptionError, Envelope, aad
from ddi_ai.security.egress import (
    ASSISTANT_CONVERSATIONS,
    BRANDING_OVERRIDES,
    CONSENT_RECORDS,
    EMAIL_ADDRESSES,
    IP_ADDRESSES,
    LEARNING_RECORDS,
    NAMES,
    PAYMENT_PROVIDER_IDS,
    PII_CATEGORIES,
    PII_CATEGORY_LABELS,
    SUPPORT_MESSAGES,
    USER_BRAND_ASSETS,
    VOICE_RECORDINGS,
)

if TYPE_CHECKING:  # pragma: no cover
    from celery import Celery

    from ddi_ai.accounts.mailer import Mailer
    from ddi_ai.branding.names import ProductNameSource
    from ddi_ai.security.anomaly import AnomalyDetector
    from ddi_ai.storage.files import FileStorage

__all__ = [
    "ACTION_EXPORT_COMPLETED",
    "ACTION_EXPORT_DOWNLOADED",
    "ACTION_EXPORT_FAILED",
    "ACTION_EXPORT_NOTICE",
    "ACTION_EXPORT_PURGED",
    "ACTION_EXPORT_REQUESTED",
    "ARCHIVE_FILES",
    "BRANDING_EXPORT_TABLES",
    "BRAND_ASSETS_DIR",
    "BUILD_TASK_NAME",
    "LEARNING_EXPORT_TABLES",
    "DOWNLOAD_WINDOW",
    "EXPORT_CATEGORY",
    "EXPORT_KEY_PREFIX",
    "NOTICE_TASK_NAME",
    "CeleryExportQueue",
    "ExportDataSource",
    "ExportDownload",
    "ExportError",
    "ExportExpired",
    "ExportInProgress",
    "ExportNotFound",
    "ExportNotReady",
    "ExportQueue",
    "ExportRequest",
    "ExportRequestStore",
    "ExportService",
    "ExportUnavailable",
    "InMemoryExportDataSource",
    "InMemoryExportRequestStore",
    "InlineExportQueue",
    "SqlExportDataSource",
    "SqlExportRequestStore",
    "UserData",
    "build_archive",
    "export_aad",
    "export_file_key",
    "load_inventory",
    "register_privacy_export_task",
    "run_export_job_sync",
    "set_export_service",
]

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------ constants

EXPORT_CATEGORY = "export"  # Envelope data key of the archive
EXPORT_KEY_PREFIX = "private/exports/"  # FileStorage key prefix (locations.store_privacy_exports)
EXPORT_SUFFIX = ".zip.enc"
DOWNLOAD_WINDOW = timedelta(days=7)  # Req 21.7
ARCHIVE_FORMAT = EXPORT_ARCHIVE_FORMAT
ARCHIVE_VERSION = 1

# Envelope categories of the fields this module decrypts (same values as the writers).
EMAIL_KEY = "email"  # users.email_ct (ddi_ai.accounts.service.EMAIL_CATEGORY)
PROFILE_KEY = "profile"  # users.display_name_ct (ddi_ai.accounts.service.PROFILE_CATEGORY)
PAYMENT_KEY = "payment"  # purchases.*_ct, users.stripe_customer_ct (ddi_ai.billing.webhooks)
ASSISTANT_KEY = "assistant"  # assistant_messages.content_ct, support_requests.transcript_ct
SUPPORT_KEY = "support"  # support_requests.contact_email_ct / message_ct (ddi_ai.assistant.handoff)
VOICE_KEY = "voice"  # voice recordings (ddi_ai.voice_engine.encryption.VOICE_CATEGORY)
ENVELOPE_CATEGORIES: tuple[str, ...] = (
    EXPORT_CATEGORY,
    EMAIL_KEY,
    PROFILE_KEY,
    PAYMENT_KEY,
    ASSISTANT_KEY,
    SUPPORT_KEY,
    VOICE_KEY,
)

ACTION_EXPORT_REQUESTED = "privacy.export_requested"
ACTION_EXPORT_COMPLETED = "privacy.export_completed"
ACTION_EXPORT_FAILED = "privacy.export_failed"
ACTION_EXPORT_NOTICE = "privacy.export_notice"
ACTION_EXPORT_DOWNLOADED = "privacy.export_downloaded"
ACTION_EXPORT_PURGED = "privacy.export_purged"

NOTICE_TEMPLATE = "export_ready"
PRIVACY_SETTINGS_PATH = "/settings/privacy"
DEFAULT_BASE_URL = "http://localhost:5173"  # same dev fallback as ddi_ai.workers.auth_mail

BUILD_TASK_NAME = "privacy.build_export"
NOTICE_TASK_NAME = "privacy.export_notice"
NOTICE_MAX_RETRIES = 5
NOTICE_RETRY_DELAY_S = 300

VOICE_PROFILE_PREFIX = "voice/profiles/{profile_id}/"  # locations.store_voice_profiles
SYSTEM_ACTOR = "system"

Status = Literal["pending", "in_progress", "completed", "failed"]
OPEN_STATUSES: tuple[str, ...] = ("pending", "in_progress")  # tables.PRIVACY_REQUEST_OPEN_STATUSES
Clock = Callable[[], datetime]
AuditSink = Callable[[AuditEntry], Awaitable[Any]]

# Archive files: name -> (description, PII categories it can hold).
ARCHIVE_FILES: Mapping[str, tuple[str, tuple[str, ...]]] = {
    "profile.json": ("Account profile and preferences", (EMAIL_ADDRESSES, NAMES, PAYMENT_PROVIDER_IDS)),
    "legal_acceptances.json": ("Accepted legal document versions", (CONSENT_RECORDS,)),
    "entitlements.json": ("Entitlements (access rights) and their validity windows", ()),
    "credit_ledger.json": ("Credit balance and Credit_Ledger entries", ()),
    "purchases.json": ("Purchases and subscriptions", (PAYMENT_PROVIDER_IDS,)),
    "courses.json": ("Owned courses and Program_Builder runs", ()),
    "consent_records.json": (
        "Consent records: voice consent, support transcript consent, consent choices",
        (CONSENT_RECORDS,),
    ),
    "voice_profiles.json": ("Voice profile metadata and the list of stored recordings", (CONSENT_RECORDS,)),
    "assistant_conversations.json": ("Assistant conversations (messages as stored, redacted)", (ASSISTANT_CONVERSATIONS,)),
    "support_requests.json": (
        "Support requests",
        (EMAIL_ADDRESSES, SUPPORT_MESSAGES, ASSISTANT_CONVERSATIONS, CONSENT_RECORDS),
    ),
    "privacy_requests.json": ("Export and deletion requests", ()),
    "audit_log.json": ("Audit_Log entries about the account", (IP_ADDRESSES,)),
    # luim-rebrand-and-custom-branding (design Part E "Privacy"; Req 15.9, 17.8, 24.12).
    "learning.json": (
        "Learning records: lesson completions with times, learning events, course completion dates, "
        "saved courses, weekly goal and milestone text",
        (LEARNING_RECORDS,),
    ),
    "practice_exam_runs.json": (
        "Practice exam runs: question ids, composition, timings, status, score and per-question results (no answers)",
        (LEARNING_RECORDS,),
    ),
    "branding.json": (
        "Your branding override and the brand images you uploaded (files under brand_assets/)",
        (BRANDING_OVERRIDES, USER_BRAND_ASSETS),
    ),
}
RECORDINGS_DIR = "voice_recordings/"
BRAND_ASSETS_DIR = "brand_assets/"

# Tables each new archive file is built from (checked against the PII markers in tests).
LEARNING_EXPORT_TABLES: tuple[str, ...] = (
    "lesson_completions",
    "learning_events",
    "course_completions",
    "saved_courses",
    "learner_goals",
    "practice_exam_runs",  # migration 0013; written to practice_exam_runs.json
)
BRANDING_EXPORT_TABLES: tuple[str, ...] = ("user_branding_override", "brand_assets")
BRAND_ASSET_KEY_PREFIX = "branding/assets/"  # ddi_ai.branding.assets.STORAGE_PREFIX

EXCLUDED_FROM_ARCHIVE: tuple[str, ...] = (
    "password hash",
    "MFA secret",
    "MFA recovery code hashes",
    "email and subscription blind indexes",
    "session, refresh and email token hashes",
    "speaker embeddings",
    "Platform secrets and keys",
    "data of other users",
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def export_file_key(request_id: uuid.UUID | str) -> str:
    """``private/exports/{id}.zip.enc``."""
    return f"{EXPORT_KEY_PREFIX}{uuid.UUID(str(request_id))}{EXPORT_SUFFIX}"


def export_aad(key: str) -> bytes:
    """AAD of a stored archive: ``storage.privacy_export.<key>`` (a copied file does not decrypt)."""
    return aad("storage", "privacy_export", key)


def _uid(value: object) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    return uuid.UUID(str(value))


def _safe_ip(value: object) -> str | None:
    """Canonical IP text for the Audit_Log, or None (e.g. a test client's ``"testclient"``)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


# ==================================================================== errors


class ExportError(Exception):
    """Base class; ``code`` and ``status`` are what the API returns (task 13.7)."""

    code = "export_error"
    status = 400
    message = "The export request could not be processed."

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.message)


class ExportInProgress(ExportError):
    code = "export_in_progress"
    status = 409
    message = "An export is already pending or in progress. Wait for it to finish."


class ExportNotFound(ExportError):
    """No such export *for this user* (another user's export looks the same)."""

    code = "export_not_found"
    status = 404
    message = "Export not found."


class ExportNotReady(ExportError):
    code = "export_not_ready"
    status = 409
    message = "The export is not ready yet."


class ExportExpired(ExportError):
    code = "export_expired"
    status = 410
    message = "The export download window has ended. Request a new export."


class ExportUnavailable(ExportError):
    code = "service_unavailable"
    status = 503
    message = "Exports are temporarily unavailable. Try again shortly."


# ==================================================================== requests


@dataclass(frozen=True)
class ExportRequest:
    """A ``privacy_requests`` row of kind ``export``."""

    id: uuid.UUID
    user_id: uuid.UUID
    status: Status
    requested_at: datetime
    completed_at: datetime | None = None
    file_key: str | None = None

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_STATUSES

    def expires_at(self, window: timedelta = DOWNLOAD_WINDOW) -> datetime | None:
        if self.status != "completed" or self.completed_at is None:
            return None
        return self.completed_at + window

    def downloadable(self, now: datetime, window: timedelta = DOWNLOAD_WINDOW) -> bool:
        expires = self.expires_at(window)
        return expires is not None and self.file_key is not None and now < expires

    def public(self, now: datetime, window: timedelta = DOWNLOAD_WINDOW) -> dict[str, Any]:
        """Status view for the privacy settings page (Req 21.6); no file key."""
        expires = self.expires_at(window)
        return {
            "id": str(self.id),
            "kind": "export",
            "status": self.status,
            "requested_at": self.requested_at.isoformat(),
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "expires_at": expires.isoformat() if expires else None,
            "downloadable": self.downloadable(now, window),
        }


@runtime_checkable
class ExportRequestStore(Protocol):
    """Export rows of ``privacy_requests``. Transitions are conditional (compare-and-set)."""

    async def create(self, user_id: uuid.UUID, now: datetime) -> ExportRequest:
        """New pending export; raises :class:`ExportInProgress` while one is open."""
        ...

    async def get(self, request_id: uuid.UUID) -> ExportRequest | None: ...

    async def list_for_user(self, user_id: uuid.UUID) -> list[ExportRequest]:
        """Newest first."""
        ...

    async def claim(self, request_id: uuid.UUID) -> ExportRequest | None:
        """pending -> in_progress; ``None`` when it was not pending."""
        ...

    async def complete(self, request_id: uuid.UUID, file_key: str, now: datetime) -> ExportRequest | None:
        """in_progress -> completed with the file key; ``None`` when it was not in progress."""
        ...

    async def fail(self, request_id: uuid.UUID) -> ExportRequest | None:
        """pending / in_progress -> failed."""
        ...

    async def completed_before(self, cutoff: datetime) -> list[ExportRequest]:
        """Completed exports that still have a file and ``completed_at <= cutoff``."""
        ...

    async def clear_file(self, request_id: uuid.UUID) -> None: ...


class InMemoryExportRequestStore:
    """Per-process store with the PostgreSQL rules (tests, DB-less development)."""

    def __init__(self) -> None:
        self.rows: dict[uuid.UUID, ExportRequest] = {}
        self._lock = threading.Lock()

    async def create(self, user_id: uuid.UUID, now: datetime) -> ExportRequest:
        with self._lock:
            if any(r.user_id == user_id and r.is_open for r in self.rows.values()):
                raise ExportInProgress()
            request = ExportRequest(uuid.uuid4(), user_id, "pending", now)
            self.rows[request.id] = request
            return request

    async def get(self, request_id: uuid.UUID) -> ExportRequest | None:
        with self._lock:
            return self.rows.get(request_id)

    async def list_for_user(self, user_id: uuid.UUID) -> list[ExportRequest]:
        with self._lock:
            rows = [r for r in self.rows.values() if r.user_id == user_id]
        return sorted(rows, key=lambda r: r.requested_at, reverse=True)

    def _move(self, request_id: uuid.UUID, allowed: Iterable[str], **changes: Any) -> ExportRequest | None:
        with self._lock:
            row = self.rows.get(request_id)
            if row is None or row.status not in tuple(allowed):
                return None
            row = replace(row, **changes)
            self.rows[request_id] = row
            return row

    async def claim(self, request_id: uuid.UUID) -> ExportRequest | None:
        return self._move(request_id, ("pending",), status="in_progress")

    async def complete(self, request_id: uuid.UUID, file_key: str, now: datetime) -> ExportRequest | None:
        return self._move(request_id, ("in_progress",), status="completed", completed_at=now, file_key=file_key)

    async def fail(self, request_id: uuid.UUID) -> ExportRequest | None:
        return self._move(request_id, OPEN_STATUSES, status="failed")

    async def completed_before(self, cutoff: datetime) -> list[ExportRequest]:
        with self._lock:
            return [
                r
                for r in self.rows.values()
                if r.status == "completed" and r.file_key and r.completed_at is not None and r.completed_at <= cutoff
            ]

    async def clear_file(self, request_id: uuid.UUID) -> None:
        with self._lock:
            row = self.rows.get(request_id)
            if row is not None:
                self.rows[request_id] = replace(row, file_key=None)


class SqlExportRequestStore:
    """``privacy_requests`` (migration 0008) rows of kind ``export``; one transaction per call."""

    def __init__(self, sessionmaker: Callable[[], Any]) -> None:
        self._maker = sessionmaker

    @staticmethod
    def _table() -> Any:
        from ddi_ai.db.tables import PrivacyRequest

        return PrivacyRequest.__table__

    @classmethod
    def _cols(cls) -> list[Any]:
        t = cls._table()
        return [t.c.id, t.c.user_id, t.c.status, t.c.requested_at, t.c.completed_at, t.c.file_key]

    @staticmethod
    def _row(row: Any) -> ExportRequest:
        m = row._mapping
        return ExportRequest(
            id=m["id"],
            user_id=m["user_id"],
            status=m["status"],
            requested_at=m["requested_at"],
            completed_at=m["completed_at"],
            file_key=m["file_key"],
        )

    async def _open_exists(self, session: Any, user_id: uuid.UUID) -> bool:
        from sqlalchemy import select

        t = self._table()
        found = await session.execute(
            select(t.c.id).where(t.c.user_id == user_id, t.c.kind == "export", t.c.status.in_(OPEN_STATUSES)).limit(1)
        )
        return found.first() is not None

    async def create(self, user_id: uuid.UUID, now: datetime) -> ExportRequest:
        from sqlalchemy import insert
        from sqlalchemy.exc import IntegrityError

        t = self._table()
        try:
            async with self._maker() as session, session.begin():
                if await self._open_exists(session, user_id):
                    raise ExportInProgress()
                row = (
                    await session.execute(
                        insert(t)
                        .values(user_id=user_id, kind="export", status="pending", requested_at=now)
                        .returning(*self._cols())
                    )
                ).one()
                return self._row(row)
        except IntegrityError:
            # A concurrent request won the partial unique index (or the user is gone).
            async with self._maker() as session:
                if await self._open_exists(session, user_id):
                    raise ExportInProgress() from None
            raise

    async def get(self, request_id: uuid.UUID) -> ExportRequest | None:
        from sqlalchemy import select

        t = self._table()
        async with self._maker() as session:
            row = (
                await session.execute(select(*self._cols()).where(t.c.id == request_id, t.c.kind == "export"))
            ).first()
        return self._row(row) if row is not None else None

    async def list_for_user(self, user_id: uuid.UUID) -> list[ExportRequest]:
        from sqlalchemy import select

        t = self._table()
        async with self._maker() as session:
            rows = (
                await session.execute(
                    select(*self._cols())
                    .where(t.c.user_id == user_id, t.c.kind == "export")
                    .order_by(t.c.requested_at.desc())
                )
            ).all()
        return [self._row(r) for r in rows]

    async def _move(self, request_id: uuid.UUID, allowed: Sequence[str], **values: Any) -> ExportRequest | None:
        from sqlalchemy import update

        t = self._table()
        async with self._maker() as session, session.begin():
            row = (
                await session.execute(
                    update(t)
                    .where(t.c.id == request_id, t.c.kind == "export", t.c.status.in_(tuple(allowed)))
                    .values(**values)
                    .returning(*self._cols())
                )
            ).first()
        return self._row(row) if row is not None else None

    async def claim(self, request_id: uuid.UUID) -> ExportRequest | None:
        return await self._move(request_id, ("pending",), status="in_progress")

    async def complete(self, request_id: uuid.UUID, file_key: str, now: datetime) -> ExportRequest | None:
        return await self._move(request_id, ("in_progress",), status="completed", completed_at=now, file_key=file_key)

    async def fail(self, request_id: uuid.UUID) -> ExportRequest | None:
        return await self._move(request_id, OPEN_STATUSES, status="failed")

    async def completed_before(self, cutoff: datetime) -> list[ExportRequest]:
        from sqlalchemy import select

        t = self._table()
        async with self._maker() as session:
            rows = (
                await session.execute(
                    select(*self._cols()).where(
                        t.c.kind == "export",
                        t.c.status == "completed",
                        t.c.file_key.is_not(None),
                        t.c.completed_at <= cutoff,
                    )
                )
            ).all()
        return [self._row(r) for r in rows]

    async def clear_file(self, request_id: uuid.UUID) -> None:
        from sqlalchemy import update

        t = self._table()
        async with self._maker() as session, session.begin():
            await session.execute(update(t).where(t.c.id == request_id).values(file_key=None))


# ==================================================================== user data


@dataclass
class UserData:
    """Raw rows of one user, as stored (ciphertext fields still encrypted).

    Each list holds plain dicts keyed by column name. Data sources must select
    explicit columns: ``password_hash``, ``mfa_secret_ct``, blind indexes and
    token hashes never reach this object.
    """

    user: dict[str, Any] | None = None
    preferences: dict[str, Any] | None = None
    legal_acceptances: list[dict[str, Any]] = field(default_factory=list)
    entitlements: list[dict[str, Any]] = field(default_factory=list)
    credit_balance: int | None = None
    ledger: list[dict[str, Any]] = field(default_factory=list)
    purchases: list[dict[str, Any]] = field(default_factory=list)
    subscriptions: list[dict[str, Any]] = field(default_factory=list)
    courses: list[dict[str, Any]] = field(default_factory=list)
    runs: list[dict[str, Any]] = field(default_factory=list)
    voice_profiles: list[dict[str, Any]] = field(default_factory=list)
    conversations: list[dict[str, Any]] = field(default_factory=list)  # each with "messages"
    support_requests: list[dict[str, Any]] = field(default_factory=list)
    audit_entries: list[dict[str, Any]] = field(default_factory=list)
    # Learning records and branding (luim-rebrand-and-custom-branding, migration 0012).
    lesson_completions: list[dict[str, Any]] = field(default_factory=list)
    learning_events: list[dict[str, Any]] = field(default_factory=list)
    course_completions: list[dict[str, Any]] = field(default_factory=list)
    saved_courses: list[dict[str, Any]] = field(default_factory=list)
    learner_goal: dict[str, Any] | None = None  # milestone_text_ct still encrypted
    branding_override: dict[str, Any] | None = None
    brand_assets: list[dict[str, Any]] = field(default_factory=list)  # owner_kind 'user' rows only
    practice_exam_runs: list[dict[str, Any]] = field(default_factory=list)  # practice_exam_runs rows


@runtime_checkable
class ExportDataSource(Protocol):
    async def collect(self, user_id: uuid.UUID) -> UserData:
        """Everything of the listed categories owned by ``user_id`` and nothing else."""
        ...

    async def email_ciphertext(self, user_id: uuid.UUID) -> bytes | None:
        """``users.email_ct`` for the notice; ``None`` when the account is gone or has no address."""
        ...


# Columns copied from users (no password hash, MFA secret, blind index or epoch).
USER_COLUMNS: tuple[str, ...] = (
    "id",
    "email_ct",
    "display_name_ct",
    "role",
    "email_verified_at",
    "mfa_enabled",
    "is_active",
    "deactivated_at",
    "deletion_state",
    "stripe_customer_ct",
    "created_at",
    "updated_at",
)
VOICE_PROFILE_COLUMNS: tuple[str, ...] = (
    "id",
    "name",
    "language",
    "style",
    "provider",
    "provider_voice_id",
    "status",
    "version",
    "quality_score",
    "consent",
    "revoked_at",
    "created_at",
    "updated_at",
)
SUBSCRIPTION_COLUMNS: tuple[str, ...] = (
    "id",
    "plan_id",
    "status",
    "current_period_end",
    "cancel_at_period_end",
    "created_at",
    "updated_at",
)
COURSE_COLUMNS: tuple[str, ...] = (
    "id",
    "slug",
    "title",
    "program_name",
    "level",
    "language",
    "status",
    "course_json",
    "created_at",
    "updated_at",
)
RUN_COLUMNS: tuple[str, ...] = (
    "id",
    "course_id",
    "program_name",
    "mode",
    "phase",
    "status",
    "params",
    "cost_usd",
    "started_at",
    "finished_at",
    "created_at",
)


LESSON_COMPLETION_COLUMNS: tuple[str, ...] = ("course_slug", "lesson_id", "completed_at")
LEARNING_EVENT_COLUMNS: tuple[str, ...] = ("id", "kind", "course_slug", "lesson_id", "season", "occurred_at")
COURSE_COMPLETION_COLUMNS: tuple[str, ...] = ("course_slug", "completed_on", "recorded_at")
SAVED_COURSE_COLUMNS: tuple[str, ...] = ("course_slug", "saved_at")
LEARNER_GOAL_COLUMNS: tuple[str, ...] = ("user_id", "weekly_goal", "milestone_text_ct", "updated_at")
# practice_exam_runs (migration 0013) holds no answers, so every column is exported as stored.
PRACTICE_EXAM_RUN_COLUMNS: tuple[str, ...] = (
    "id",
    "course_slug",
    "question_ids",
    "kept_question_ids",
    "new_question_ids",
    "previous_run_id",
    "count",
    "pass_mark",
    "started_at",
    "status",
    "submitted_at",
    "earned",
    "total",
    "passed",
    "results",
)
BRANDING_OVERRIDE_COLUMNS: tuple[str, ...] = ("values", "version", "updated_at")
# storage_key is read to add the file; it is not written to branding.json.
BRAND_ASSET_COLUMNS: tuple[str, ...] = (
    "id",
    "role",
    "format",
    "width",
    "height",
    "byte_size",
    "sha256",
    "rep_color",
    "opaque",
    "storage_key",
    "created_at",
)


def _pick(row: Mapping[str, Any], columns: Iterable[str]) -> dict[str, Any]:
    return {c: copy.deepcopy(row.get(c)) for c in columns}


class InMemoryExportDataSource:
    """Rows held in lists, filtered by owner with the SQL rules (tests).

    Fill the attributes with dicts using the column names of
    :mod:`ddi_ai.db.tables`. ``audit`` is an
    :class:`~ddi_ai.security.audit.InMemoryAuditStore` (optional).
    """

    def __init__(self, audit: Any | None = None) -> None:
        self.users: dict[uuid.UUID, dict[str, Any]] = {}
        self.preferences: dict[uuid.UUID, dict[str, Any]] = {}
        self.legal_acceptances: list[dict[str, Any]] = []
        self.entitlements: list[dict[str, Any]] = []
        self.credit_balances: dict[uuid.UUID, int] = {}
        self.ledger: list[dict[str, Any]] = []
        self.purchases: list[dict[str, Any]] = []
        self.subscriptions: list[dict[str, Any]] = []
        self.course_listings: list[dict[str, Any]] = []  # slug, kind, owner_user_id
        self.courses: list[dict[str, Any]] = []
        self.program_runs: list[dict[str, Any]] = []  # program_runs_billing (run_id, user_id, ...)
        self.generation_runs: list[dict[str, Any]] = []
        self.voice_profiles: list[dict[str, Any]] = []  # owner_id = str(user id)
        self.conversations: list[dict[str, Any]] = []
        self.messages: list[dict[str, Any]] = []
        self.support_requests: list[dict[str, Any]] = []
        # luim-rebrand-and-custom-branding rows (user_id / owner_user_id = the owner).
        self.lesson_completions: list[dict[str, Any]] = []
        self.learning_events: list[dict[str, Any]] = []
        self.course_completions: list[dict[str, Any]] = []
        self.saved_courses: list[dict[str, Any]] = []
        self.learner_goals: list[dict[str, Any]] = []
        self.branding_overrides: list[dict[str, Any]] = []
        self.brand_assets: list[dict[str, Any]] = []  # owner_kind, owner_user_id, ...
        self.practice_exam_runs: list[dict[str, Any]] = []  # user_id = the owner
        self.audit = audit

    @staticmethod
    def _owned(rows: Iterable[Mapping[str, Any]], user_id: uuid.UUID, key: str = "user_id") -> list[dict[str, Any]]:
        return [copy.deepcopy(dict(r)) for r in rows if r.get(key) == user_id]

    @staticmethod
    def _same_user(value: object, user_id: uuid.UUID) -> bool:
        return value is not None and str(value) == str(user_id)

    async def collect(self, user_id: uuid.UUID) -> UserData:
        user = self.users.get(user_id)
        owned_slugs = {
            r["slug"] for r in self.course_listings if r.get("kind") == "custom" and r.get("owner_user_id") == user_id
        }
        billing = {r["run_id"]: r for r in self.program_runs if r.get("user_id") == user_id}
        runs = []
        for run in self.generation_runs:
            meta = billing.get(run.get("id"))
            if meta is not None:
                runs.append({**_pick(run, RUN_COLUMNS), **_run_billing(meta)})
        conversations = []
        for conv in self._owned(self.conversations, user_id):
            messages = sorted(
                (copy.deepcopy(m) for m in self.messages if m.get("conversation_id") == conv["id"]),
                key=lambda m: m.get("created_at") or datetime.min.replace(tzinfo=UTC),
            )
            conversations.append(
                {
                    "id": conv["id"],
                    "created_at": conv.get("created_at"),
                    "last_message_at": conv.get("last_message_at"),
                    "messages": [_pick(m, ("id", "role", "content_ct", "created_at")) for m in messages],
                }
            )
        audit_entries: list[dict[str, Any]] = []
        if self.audit is not None:
            uid = str(user_id)
            for rec in self.audit.records:
                if rec.actor_id == uid or rec.target_id == uid:
                    audit_entries.append(
                        {
                            "seq": rec.seq,
                            "ts": rec.ts,
                            "actor_id": rec.actor_id,
                            "target_id": rec.target_id,
                            "action": rec.action,
                            "outcome": rec.outcome,
                            "source_ip": rec.source_ip,
                            "details": copy.deepcopy(rec.details),
                        }
                    )
        return UserData(
            user=_pick(user, USER_COLUMNS) if user is not None else None,
            preferences=copy.deepcopy(self.preferences.get(user_id)),
            legal_acceptances=self._owned(self.legal_acceptances, user_id),
            entitlements=self._owned(self.entitlements, user_id),
            credit_balance=self.credit_balances.get(user_id),
            ledger=self._owned(self.ledger, user_id),
            purchases=self._owned(self.purchases, user_id),
            subscriptions=[_pick(r, SUBSCRIPTION_COLUMNS) for r in self._owned(self.subscriptions, user_id)],
            courses=[_pick(c, COURSE_COLUMNS) for c in self.courses if c.get("slug") in owned_slugs],
            runs=runs,
            voice_profiles=[
                _pick(r, VOICE_PROFILE_COLUMNS) for r in self.voice_profiles if r.get("owner_id") == str(user_id)
            ],
            conversations=conversations,
            support_requests=self._owned(self.support_requests, user_id),
            audit_entries=audit_entries,
            **self._learning_and_branding(user_id),
        )

    def _learning_and_branding(self, user_id: uuid.UUID) -> dict[str, Any]:
        def owned(rows: Iterable[Mapping[str, Any]], columns: Iterable[str], key: str = "user_id") -> list[dict[str, Any]]:
            cols = tuple(columns)
            return [_pick(r, cols) for r in rows if self._same_user(r.get(key), user_id)]

        goals = owned(self.learner_goals, LEARNER_GOAL_COLUMNS)
        overrides = owned(self.branding_overrides, BRANDING_OVERRIDE_COLUMNS)
        assets = [
            _pick(r, BRAND_ASSET_COLUMNS)
            for r in self.brand_assets
            if r.get("owner_kind") == "user" and self._same_user(r.get("owner_user_id"), user_id)
        ]
        return {
            "lesson_completions": owned(self.lesson_completions, LESSON_COMPLETION_COLUMNS),
            "learning_events": owned(self.learning_events, LEARNING_EVENT_COLUMNS),
            "course_completions": owned(self.course_completions, COURSE_COMPLETION_COLUMNS),
            "saved_courses": owned(self.saved_courses, SAVED_COURSE_COLUMNS),
            "learner_goal": goals[0] if goals else None,
            "branding_override": overrides[0] if overrides else None,
            "brand_assets": assets,
            "practice_exam_runs": owned(self.practice_exam_runs, PRACTICE_EXAM_RUN_COLUMNS),
        }

    async def email_ciphertext(self, user_id: uuid.UUID) -> bytes | None:
        user = self.users.get(user_id)
        if user is None:
            return None
        return user.get("email_ct")


def _run_billing(meta: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "billing_state": meta.get("state"),
        "estimate_usd": meta.get("estimate_usd"),
        "actual_usd": meta.get("actual_usd"),
    }


class SqlExportDataSource:
    """Reads one user's rows from PostgreSQL in a single REPEATABLE READ snapshot."""

    def __init__(self, sessionmaker: Callable[[], Any]) -> None:
        self._maker = sessionmaker

    async def collect(self, user_id: uuid.UUID) -> UserData:
        from sqlalchemy import or_, select

        from ddi_ai.db import tables as tb

        users = tb.User.__table__
        prefs = tb.UserPreference.__table__
        legal = tb.LegalAcceptance.__table__
        ents = tb.Entitlement.__table__
        accounts = tb.CreditAccount.__table__
        ledger = tb.CreditLedgerEntry.__table__
        purchases = tb.Purchase.__table__
        subs = tb.Subscription.__table__
        listings = tb.CourseListing.__table__
        courses = tb.Course.__table__
        billing = tb.ProgramRunBilling.__table__
        runs = tb.GenerationRun.__table__
        profiles = tb.VoiceProfile.__table__
        convs = tb.AssistantConversation.__table__
        msgs = tb.AssistantMessage.__table__
        support = tb.SupportRequest.__table__
        audit = tb.AuditLogEntry.__table__

        def maps(result: Any) -> list[dict[str, Any]]:
            return [dict(r._mapping) for r in result.all()]

        uid = str(user_id)
        async with self._maker() as session:
            await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            ex = session.execute
            user_rows = maps(await ex(select(*(users.c[c] for c in USER_COLUMNS)).where(users.c.id == user_id)))
            pref_rows = maps(
                await ex(select(prefs.c.playback_speed, prefs.c.updated_at).where(prefs.c.user_id == user_id))
            )
            balance = (await ex(select(accounts.c.available).where(accounts.c.user_id == user_id))).scalar()
            data = UserData(
                user=user_rows[0] if user_rows else None,
                preferences=pref_rows[0] if pref_rows else None,
                legal_acceptances=maps(
                    await ex(
                        select(legal.c.id, legal.c.doc_type, legal.c.version, legal.c.accepted_at)
                        .where(legal.c.user_id == user_id)
                        .order_by(legal.c.accepted_at)
                    )
                ),
                entitlements=maps(
                    await ex(
                        select(
                            ents.c.id,
                            ents.c.scope_kind,
                            ents.c.scope_ref,
                            ents.c.source,
                            ents.c.source_ref,
                            ents.c.status,
                            ents.c.valid_from,
                            ents.c.valid_until,
                            ents.c.created_at,
                            ents.c.updated_at,
                        )
                        .where(ents.c.user_id == user_id)
                        .order_by(ents.c.created_at)
                    )
                ),
                credit_balance=int(balance) if balance is not None else None,
                ledger=maps(
                    await ex(
                        select(
                            ledger.c.id,
                            ledger.c.kind,
                            ledger.c.amount,
                            ledger.c.reservation_id,
                            ledger.c.purchase_id,
                            ledger.c.run_id,
                            ledger.c.actor_id,
                            ledger.c.reason,
                            ledger.c.created_at,
                        )
                        .where(ledger.c.user_id == user_id)
                        .order_by(ledger.c.id)
                    )
                ),
                purchases=maps(
                    await ex(
                        select(
                            purchases.c.id,
                            purchases.c.plan_id,
                            purchases.c.plan_type,
                            purchases.c.amount,
                            purchases.c.currency,
                            purchases.c.customer_ct,
                            purchases.c.subscription_ct,
                            purchases.c.status,
                            purchases.c.credits_granted,
                            purchases.c.created_at,
                            purchases.c.updated_at,
                        )
                        .where(purchases.c.user_id == user_id)
                        .order_by(purchases.c.created_at)
                    )
                ),
                subscriptions=maps(
                    await ex(select(*(subs.c[c] for c in SUBSCRIPTION_COLUMNS)).where(subs.c.user_id == user_id))
                ),
                courses=maps(
                    await ex(
                        select(*(courses.c[c] for c in COURSE_COLUMNS))
                        .join(listings, listings.c.slug == courses.c.slug)
                        .where(listings.c.kind == "custom", listings.c.owner_user_id == user_id)
                    )
                ),
                runs=maps(
                    await ex(
                        select(
                            *(runs.c[c] for c in RUN_COLUMNS),
                            billing.c.state.label("billing_state"),
                            billing.c.estimate_usd,
                            billing.c.actual_usd,
                        )
                        .join(billing, billing.c.run_id == runs.c.id)
                        .where(billing.c.user_id == user_id)
                        .order_by(runs.c.created_at)
                    )
                ),
                voice_profiles=maps(
                    await ex(
                        select(*(profiles.c[c] for c in VOICE_PROFILE_COLUMNS))
                        .where(profiles.c.owner_id == uid)
                        .order_by(profiles.c.created_at)
                    )
                ),
                support_requests=maps(
                    await ex(
                        select(
                            support.c.id,
                            support.c.contact_email_ct,
                            support.c.message_ct,
                            support.c.transcript_consent,
                            support.c.transcript_ct,
                            support.c.created_at,
                        )
                        .where(support.c.user_id == user_id)
                        .order_by(support.c.created_at)
                    )
                ),
                audit_entries=maps(
                    await ex(
                        select(
                            audit.c.seq,
                            audit.c.ts,
                            audit.c.actor_id,
                            audit.c.target_id,
                            audit.c.action,
                            audit.c.outcome,
                            audit.c.source_ip,
                            audit.c.details,
                        )
                        .where(or_(audit.c.actor_id == uid, audit.c.target_id == uid))
                        .order_by(audit.c.seq)
                    )
                ),
            )
            conversations = maps(
                await ex(
                    select(convs.c.id, convs.c.created_at, convs.c.last_message_at)
                    .where(convs.c.user_id == user_id)
                    .order_by(convs.c.created_at)
                )
            )
            if conversations:
                message_rows = maps(
                    await ex(
                        select(msgs.c.id, msgs.c.conversation_id, msgs.c.role, msgs.c.content_ct, msgs.c.created_at)
                        .where(msgs.c.conversation_id.in_([c["id"] for c in conversations]))
                        .order_by(msgs.c.created_at)
                    )
                )
                by_conv: dict[Any, list[dict[str, Any]]] = {}
                for m in message_rows:
                    by_conv.setdefault(m.pop("conversation_id"), []).append(m)
                for conv in conversations:
                    conv["messages"] = by_conv.get(conv["id"], [])
            data.conversations = conversations

            # Learning records and branding (migration 0012), same snapshot.
            completions = tb.LessonCompletion.__table__
            events = tb.LearningEvent.__table__
            course_done = tb.CourseCompletion.__table__
            saved = tb.SavedCourse.__table__
            goals = tb.LearnerGoal.__table__
            override = tb.UserBrandingOverride.__table__
            assets = tb.BrandAsset.__table__
            data.lesson_completions = maps(
                await ex(
                    select(*(completions.c[c] for c in LESSON_COMPLETION_COLUMNS))
                    .where(completions.c.user_id == user_id)
                    .order_by(completions.c.completed_at, completions.c.course_slug, completions.c.lesson_id)
                )
            )
            data.learning_events = maps(
                await ex(
                    select(*(events.c[c] for c in LEARNING_EVENT_COLUMNS))
                    .where(events.c.user_id == user_id)
                    .order_by(events.c.occurred_at, events.c.id)
                )
            )
            data.course_completions = maps(
                await ex(
                    select(*(course_done.c[c] for c in COURSE_COMPLETION_COLUMNS))
                    .where(course_done.c.user_id == user_id)
                    .order_by(course_done.c.completed_on, course_done.c.course_slug)
                )
            )
            data.saved_courses = maps(
                await ex(
                    select(*(saved.c[c] for c in SAVED_COURSE_COLUMNS))
                    .where(saved.c.user_id == user_id)
                    .order_by(saved.c.saved_at, saved.c.course_slug)
                )
            )
            goal_rows = maps(
                await ex(select(*(goals.c[c] for c in LEARNER_GOAL_COLUMNS)).where(goals.c.user_id == user_id))
            )
            data.learner_goal = goal_rows[0] if goal_rows else None
            override_rows = maps(
                await ex(
                    select(*(override.c[c] for c in BRANDING_OVERRIDE_COLUMNS)).where(override.c.user_id == user_id)
                )
            )
            data.branding_override = override_rows[0] if override_rows else None
            data.brand_assets = maps(
                await ex(
                    select(*(assets.c[c] for c in BRAND_ASSET_COLUMNS))
                    .where(assets.c.owner_kind == "user", assets.c.owner_user_id == user_id)
                    .order_by(assets.c.created_at, assets.c.id)
                )
            )
            exam_runs = tb.PracticeExamRun.__table__
            data.practice_exam_runs = maps(
                await ex(
                    select(*(exam_runs.c[c] for c in PRACTICE_EXAM_RUN_COLUMNS))
                    .where(exam_runs.c.user_id == user_id)
                    .order_by(exam_runs.c.started_at, exam_runs.c.id)
                )
            )
        for entry in data.audit_entries:
            if entry.get("source_ip") is not None:
                entry["source_ip"] = str(entry["source_ip"])
        return data

    async def email_ciphertext(self, user_id: uuid.UUID) -> bytes | None:
        from sqlalchemy import select

        from ddi_ai.db.tables import User

        users = User.__table__
        async with self._maker() as session:
            row = (await session.execute(select(users.c.email_ct).where(users.c.id == user_id))).first()
        if row is None or row[0] is None:
            return None
        return bytes(row[0])


# ==================================================================== archive


@runtime_checkable
class RecordingReader(Protocol):
    """What :class:`~ddi_ai.voice_engine.encryption.VoiceVault` offers for reading recordings."""

    def list(self, prefix: str, *, suffix: str | None = None) -> list[str]: ...

    def read(self, key: str) -> bytes: ...


def load_inventory(path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """Purpose and retention per category from ``docs/privacy/pii_inventory.yaml``; ``{}`` if unreadable."""
    target = Path(path) if path is not None else Path(__file__).resolve().parents[2] / "docs/privacy/pii_inventory.yaml"
    try:
        import yaml

        doc = yaml.safe_load(target.read_text("utf-8")) or {}
        categories = doc.get("categories") or {}
        out: dict[str, dict[str, Any]] = {}
        for cat, entry in categories.items():
            if isinstance(entry, Mapping):
                out[str(cat)] = {
                    "purpose": " ".join(str(entry.get("purpose") or "").split()) or None,
                    "retention": " ".join(str(entry.get("retention") or "").split()) or None,
                    "retention_key": entry.get("retention_key"),
                }
        return out
    except Exception as exc:  # noqa: BLE001 - the archive still lists categories and labels
        logger.warning("PII inventory not loaded for exports (%s)", type(exc).__name__)
        return {}


def _plain(value: Any) -> Any:
    """JSON-ready copy: datetimes ISO 8601, UUIDs and Decimals as strings, bytes never."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, uuid.UUID | Decimal):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_plain(v) for v in value]
    if isinstance(value, bytes | bytearray | memoryview):
        return None  # ciphertext is never exported as such
    return str(value)


class _Decryptor:
    def __init__(self, envelope: Envelope) -> None:
        self.envelope = envelope
        self.failures = 0

    def text(self, category: str, ciphertext: Any, table: str, column: str, row_id: object) -> str | None:
        if ciphertext is None:
            return None
        try:
            return self.envelope.decrypt_text(category, bytes(ciphertext), aad(table, column, row_id))
        except (DecryptionError, TypeError):
            self.failures += 1
            return None


def _profile(data: UserData, dec: _Decryptor) -> dict[str, Any]:
    user = data.user or {}
    uid = user.get("id")
    email = dec.text(EMAIL_KEY, user.get("email_ct"), "users", "email_ct", uid)
    profile = {
        "user_id": uid,
        "email": email,
        "display_name": dec.text(PROFILE_KEY, user.get("display_name_ct"), "users", "display_name_ct", uid),
        "role": user.get("role"),
        "email_verified_at": user.get("email_verified_at"),
        "mfa_enabled": user.get("mfa_enabled"),
        "is_active": user.get("is_active"),
        "deactivated_at": user.get("deactivated_at"),
        "deletion_state": user.get("deletion_state"),
        "payment_customer_id": dec.text(
            PAYMENT_KEY, user.get("stripe_customer_ct"), "users", "stripe_customer_ct", uid
        ),
        "created_at": user.get("created_at"),
        "updated_at": user.get("updated_at"),
    }
    return {"profile": profile, "preferences": data.preferences}


def _purchases(data: UserData, dec: _Decryptor) -> dict[str, Any]:
    out = []
    for p in data.purchases:
        row = {k: v for k, v in p.items() if k not in ("customer_ct", "subscription_ct", "user_id", "checkout_session_id")}
        row["payment_customer_id"] = dec.text(PAYMENT_KEY, p.get("customer_ct"), "purchases", "customer_ct", p.get("id"))
        row["payment_subscription_id"] = dec.text(
            PAYMENT_KEY, p.get("subscription_ct"), "purchases", "subscription_ct", p.get("id")
        )
        out.append(row)
    subscriptions = [{k: v for k, v in s.items() if k in SUBSCRIPTION_COLUMNS} for s in data.subscriptions]
    return {"purchases": out, "subscriptions": subscriptions}


def _conversations(data: UserData, dec: _Decryptor) -> list[dict[str, Any]]:
    out = []
    for conv in data.conversations:
        out.append(
            {
                "id": conv.get("id"),
                "created_at": conv.get("created_at"),
                "last_message_at": conv.get("last_message_at"),
                "messages": [
                    {
                        "id": m.get("id"),
                        "role": m.get("role"),
                        "content": dec.text(
                            ASSISTANT_KEY, m.get("content_ct"), "assistant_messages", "content_ct", m.get("id")
                        ),
                        "created_at": m.get("created_at"),
                    }
                    for m in conv.get("messages", [])
                ],
            }
        )
    return out


def _support(data: UserData, dec: _Decryptor) -> list[dict[str, Any]]:
    out = []
    for s in data.support_requests:
        sid = s.get("id")
        out.append(
            {
                "id": sid,
                "contact_email": dec.text(SUPPORT_KEY, s.get("contact_email_ct"), "support_requests", "contact_email_ct", sid),
                "message": dec.text(SUPPORT_KEY, s.get("message_ct"), "support_requests", "message_ct", sid),
                "transcript_consent": s.get("transcript_consent"),
                "transcript": dec.text(ASSISTANT_KEY, s.get("transcript_ct"), "support_requests", "transcript_ct", sid),
                "created_at": s.get("created_at"),
            }
        )
    return out


def _audit_entries(data: UserData, user_id: uuid.UUID) -> list[dict[str, Any]]:
    """Entries about the user; others' identities, IPs and details are left out."""
    uid = str(user_id)
    out = []
    for e in data.audit_entries:
        actor, target = e.get("actor_id"), e.get("target_id")
        own = actor == uid
        if own:
            actor_view = "you"
        elif actor in (ANONYMOUS_ACTOR, SYSTEM_ACTOR, None):
            actor_view = SYSTEM_ACTOR if actor == SYSTEM_ACTOR else ANONYMOUS_ACTOR
        else:
            actor_view = "other"
        target_view = None if target is None else ("you" if target == uid else "other")
        entry: dict[str, Any] = {
            "seq": e.get("seq"),
            "ts": e.get("ts"),
            "action": e.get("action"),
            "outcome": e.get("outcome"),
            "actor": actor_view,
            "target": target_view,
        }
        if own:
            entry["source_ip"] = e.get("source_ip")
            if target_view in (None, "you"):
                entry["details"] = e.get("details") or {}
        out.append(entry)
    return out


def _ledger(data: UserData, user_id: uuid.UUID) -> list[dict[str, Any]]:
    """Ledger entries; an Admin's user id in ``actor_id`` is replaced by ``admin``."""
    uid = str(user_id)
    out = []
    for e in data.ledger:
        row = {k: v for k, v in e.items() if k != "user_id"}
        actor = e.get("actor_id")
        row["actor_id"] = "you" if actor == uid else (SYSTEM_ACTOR if actor in (SYSTEM_ACTOR, None) else "admin")
        out.append(row)
    return out


def _consents(data: UserData, support: Sequence[Mapping[str, Any]], audit_view: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "legal_acceptances": data.legal_acceptances,
        "voice_consents": [
            {"voice_profile_id": p.get("id"), "consent": p.get("consent")} for p in data.voice_profiles if p.get("consent")
        ],
        "support_transcript_consents": [
            {"support_request_id": s.get("id"), "transcript_consent": s.get("transcript_consent"), "at": s.get("created_at")}
            for s in support
        ],
        "consent_choices": [e for e in audit_view if "consent" in str(e.get("action") or "")],
    }


def _recordings(
    data: UserData, reader: RecordingReader | None
) -> tuple[dict[Any, list[dict[str, Any]]], dict[str, bytes], int]:
    """Per profile id: recording entries; plus archive path -> bytes; plus unavailable count."""
    listing: dict[Any, list[dict[str, Any]]] = {}
    files: dict[str, bytes] = {}
    failures = 0
    if reader is None:
        return listing, files, failures
    for profile in data.voice_profiles:
        pid = profile.get("id")
        prefix = VOICE_PROFILE_PREFIX.format(profile_id=pid)
        entries: list[dict[str, Any]] = []
        try:
            keys = reader.list(prefix)
        except Exception as exc:  # noqa: BLE001
            logger.warning("voice recordings not listed for an export (%s)", type(exc).__name__)
            failures += 1
            keys = []
        for key in keys:
            logical = key[: -len(".enc")] if key.endswith(".enc") else key
            relative = logical[len(prefix):] if logical.startswith(prefix) else logical.rsplit("/", 1)[-1]
            path = f"{RECORDINGS_DIR}{pid}/{relative}"
            try:
                files[path] = reader.read(key)
                entries.append({"file": path, "included": True})
            except Exception as exc:  # noqa: BLE001 - VoiceDataUnavailable, missing file
                logger.warning("voice recording not added to an export (%s)", type(exc).__name__)
                failures += 1
                entries.append({"file": path, "included": False})
        listing[pid] = entries
    return listing, files, failures


@runtime_checkable
class AssetReader(Protocol):
    """Reads Brand_Asset files (the private :class:`~ddi_ai.storage.files.FileStorage`)."""

    def read_bytes(self, key: str) -> bytes: ...


def _learning(data: UserData, dec: _Decryptor, user_id: uuid.UUID) -> dict[str, Any]:
    """``learning.json``: completions, events, completion dates, saved list, goal and milestone text."""
    goal = data.learner_goal
    goals: dict[str, Any] | None = None
    if goal is not None:
        goals = {
            "weekly_goal": goal.get("weekly_goal"),
            # AAD learner_goals.milestone_text_ct.<user_id>, the owner's id (ddi_ai.learning.service).
            "milestone_text": dec.text(
                PROFILE_KEY, goal.get("milestone_text_ct"), "learner_goals", "milestone_text_ct", user_id
            ),
            "updated_at": goal.get("updated_at"),
        }
    return {
        "lesson_completions": [_pick(r, LESSON_COMPLETION_COLUMNS) for r in data.lesson_completions],
        "learning_events": [_pick(r, LEARNING_EVENT_COLUMNS) for r in data.learning_events],
        "course_completions": [_pick(r, COURSE_COMPLETION_COLUMNS) for r in data.course_completions],
        "saved_courses": [_pick(r, SAVED_COURSE_COLUMNS) for r in data.saved_courses],
        "goals": goals,
    }


def _asset_archive_path(row: Mapping[str, Any]) -> tuple[str, str] | None:
    """``(storage key, archive path)`` of a user Brand_Asset, or ``None`` for an unexpected key."""
    key = row.get("storage_key")
    try:
        asset_id = str(uuid.UUID(str(row.get("id"))))
    except (TypeError, ValueError):
        return None
    if not isinstance(key, str) or not key.startswith(BRAND_ASSET_KEY_PREFIX):
        return None
    name = key[len(BRAND_ASSET_KEY_PREFIX):]
    stem, dot, ext = name.partition(".")
    if stem != asset_id or not dot or ext not in ("png", "jpg", "jpeg", "webp"):
        return None
    return key, f"{BRAND_ASSETS_DIR}{asset_id}.{ext}"


def _branding(data: UserData, reader: AssetReader | None) -> tuple[dict[str, Any], dict[str, bytes], int]:
    """``branding.json`` (override and asset metadata), the asset files by archive path, failures."""
    files: dict[str, bytes] = {}
    failures = 0
    assets: list[dict[str, Any]] = []
    for row in data.brand_assets:
        entry = {c: row.get(c) for c in BRAND_ASSET_COLUMNS if c != "storage_key"}
        for name in ("sha256", "rep_color"):
            if isinstance(entry.get(name), str):
                entry[name] = entry[name].strip()
        paths = _asset_archive_path(row)
        included = False
        if paths is not None and reader is not None:
            key, path = paths
            try:
                files[path] = reader.read_bytes(key)
                included = True
            except Exception as exc:  # noqa: BLE001 - missing file, storage error: listed as not included
                logger.warning("brand asset not added to an export (%s)", type(exc).__name__)
        if not included:
            failures += 1
        entry["file"] = paths[1] if paths is not None else None
        entry["included"] = included
        assets.append(entry)
    override = data.branding_override
    body = {
        "override": None if override is None else _pick(override, BRANDING_OVERRIDE_COLUMNS),
        "assets": assets,
    }
    return body, files, failures


def _dump(value: Any) -> bytes:
    return json.dumps(_plain(value), ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")


def build_archive(
    data: UserData,
    envelope: Envelope,
    *,
    request: ExportRequest,
    generated_at: datetime,
    privacy_requests: Sequence[ExportRequest] = (),
    recordings: RecordingReader | None = None,
    inventory: Mapping[str, Mapping[str, Any]] | None = None,
    brand_assets: AssetReader | None = None,
) -> tuple[bytes, dict[str, int]]:
    """The ZIP bytes for ``request.user_id`` and counts for the audit entry (no content).

    ``brand_assets`` reads the user's Brand_Asset files, which are added under
    :data:`BRAND_ASSETS_DIR`; a file that cannot be read is listed with ``included: false``
    and counted in ``unavailable_fields``.
    """
    user_id = request.user_id
    dec = _Decryptor(envelope)
    support = _support(data, dec)
    audit_view = _audit_entries(data, user_id)
    rec_listing, rec_files, rec_failures = _recordings(data, recordings)
    profiles = [{**p, "recordings": rec_listing.get(p.get("id"), [])} for p in data.voice_profiles]
    branding_view, asset_files, asset_failures = _branding(data, brand_assets)
    rec_failures += asset_failures

    contents: dict[str, Any] = {
        "profile.json": _profile(data, dec),
        "legal_acceptances.json": data.legal_acceptances,
        "entitlements.json": data.entitlements,
        "credit_ledger.json": {"balance": data.credit_balance, "entries": _ledger(data, user_id)},
        "purchases.json": _purchases(data, dec),
        "courses.json": {"courses": data.courses, "runs": data.runs},
        "consent_records.json": _consents(data, support, audit_view),
        "voice_profiles.json": profiles,
        "assistant_conversations.json": _conversations(data, dec),
        "support_requests.json": support,
        "privacy_requests.json": [
            {
                "id": r.id,
                "kind": "export",
                "status": r.status,
                "requested_at": r.requested_at,
                "completed_at": r.completed_at,
            }
            for r in privacy_requests
        ],
        "audit_log.json": audit_view,
        "learning.json": _learning(data, dec, user_id),
        "practice_exam_runs.json": [_pick(r, PRACTICE_EXAM_RUN_COLUMNS) for r in data.practice_exam_runs],
        "branding.json": branding_view,
    }

    inv = inventory or {}
    files_by_category: dict[str, list[str]] = {c: [] for c in PII_CATEGORIES}
    for name, (_desc, cats) in ARCHIVE_FILES.items():
        for c in cats:
            files_by_category[c].append(name)
    if rec_files:
        files_by_category[VOICE_RECORDINGS].append(RECORDINGS_DIR)
    if asset_files:
        files_by_category[USER_BRAND_ASSETS].append(BRAND_ASSETS_DIR)
    categories = [
        {
            "id": c,
            "label": PII_CATEGORY_LABELS.get(c, c),
            "purpose": (inv.get(c) or {}).get("purpose"),
            "retention": (inv.get(c) or {}).get("retention"),
            "files": files_by_category[c],
        }
        for c in PII_CATEGORIES
    ]

    def count(value: Any) -> int:
        if isinstance(value, list):
            return len(value)
        if isinstance(value, Mapping):
            return sum(len(v) for v in value.values() if isinstance(v, list)) or 1
        return 1

    manifest = {
        "format": ARCHIVE_FORMAT,
        "version": ARCHIVE_VERSION,
        "export_id": request.id,
        "user_id": user_id,
        "requested_at": request.requested_at,
        "generated_at": generated_at,
        "files": {
            name: {"description": ARCHIVE_FILES[name][0], "pii_categories": list(ARCHIVE_FILES[name][1]), "records": count(v)}
            for name, v in contents.items()
        },
        "voice_recording_files": sorted(rec_files),
        "brand_asset_files": sorted(asset_files),
        "unavailable_fields": dec.failures + rec_failures,
        "excluded": list(EXCLUDED_FROM_ARCHIVE),
    }

    stamp = generated_at.astimezone(UTC)
    date_time = (max(stamp.year, 1980), stamp.month, stamp.day, stamp.hour, stamp.minute, stamp.second)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:

        def put(name: str, payload: bytes) -> None:
            info = zipfile.ZipInfo(name, date_time=date_time)
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, payload)

        put("manifest.json", _dump(manifest))
        put("categories.json", _dump(categories))
        for name, value in contents.items():
            put(name, _dump(value))
        for path in sorted(rec_files):
            put(path, rec_files[path])
        for path in sorted(asset_files):
            put(path, asset_files[path])
    stats = {
        "files": len(contents) + 2 + len(rec_files) + len(asset_files),
        "unavailable_fields": dec.failures + rec_failures,
        "audit_entries": len(audit_view),
        "conversations": len(contents["assistant_conversations.json"]),
    }
    return buf.getvalue(), stats


# ==================================================================== queue


@runtime_checkable
class ExportQueue(Protocol):
    async def enqueue(self, request_id: uuid.UUID) -> None: ...


class InlineExportQueue:
    """Runs the export in-process right away (tests, single-process dev). Set ``service`` after construction."""

    def __init__(self, service: ExportService | None = None) -> None:
        self.service = service
        self.results: list[str] = []

    async def enqueue(self, request_id: uuid.UUID) -> None:
        if self.service is None:
            raise RuntimeError("InlineExportQueue.service is not set")
        self.results.append(await self.service.run(request_id))


class CeleryExportQueue:
    """Sends :data:`BUILD_TASK_NAME` to the worker; the payload is the request id only."""

    def __init__(self, app: Celery | None = None) -> None:
        self._app = app

    def _celery(self) -> Celery:
        if self._app is None:
            from ddi_ai.workers.celery_app import app

            self._app = app
        return self._app

    async def enqueue(self, request_id: uuid.UUID) -> None:
        await asyncio.to_thread(self._celery().send_task, BUILD_TASK_NAME, args=[str(request_id)])


# ==================================================================== service


@dataclass(frozen=True)
class ExportDownload:
    filename: str
    content: bytes = field(repr=False)
    media_type: str = "application/zip"


class ExportService:
    """Request, build, notify, download and purge data exports (see the module docstring)."""

    def __init__(
        self,
        requests: ExportRequestStore,
        data: ExportDataSource,
        storage: FileStorage,
        envelope: Envelope,
        *,
        audit: AuditSink,
        mailer: Mailer | None = None,
        queue: ExportQueue | None = None,
        detector: AnomalyDetector | None = None,
        recordings: RecordingReader | None = None,
        inventory: Mapping[str, Mapping[str, Any]] | None = None,
        brand_assets: AssetReader | None = None,
        app_name: str = DEFAULT_APP_NAME,
        product_name: ProductNameSource | None = None,
        base_url: str = DEFAULT_BASE_URL,
        clock: Clock = _utc_now,
        download_window: timedelta = DOWNLOAD_WINDOW,
    ) -> None:
        if download_window <= timedelta(0):
            raise ValueError("download_window must be positive")
        self.requests = requests
        self.data = data
        self.storage = storage
        self.envelope = envelope
        self.audit = audit
        self.mailer = mailer
        self.queue = queue
        self.detector = detector
        self.recordings = recordings
        # Brand_Asset files live in the same private file storage (ddi_ai.branding.assets).
        self.brand_assets = brand_assets if brand_assets is not None else storage
        self.inventory = inventory if inventory is not None else load_inventory()
        self.app_name = app_name
        # Org-resolved Product_Name for the export notice (Req 1.7); app_name when absent.
        self.product_name = product_name
        self.base_url = base_url.rstrip("/")
        self.clock = clock
        self.download_window = download_window

    async def _audit(
        self,
        action: str,
        outcome: Literal["success", "failure"],
        *,
        actor_id: str | None,
        target_id: str | None,
        details: Mapping[str, Any],
        ip: str | None = None,
    ) -> None:
        await self.audit(
            AuditEntry(
                action=action,
                outcome=outcome,
                actor_id=actor_id,
                target_id=target_id,
                source_ip=_safe_ip(ip),
                details=dict(details),
                ts=self.clock(),
            )
        )

    # -- request ---------------------------------------------------------

    async def request(self, user_id: object, *, ip: str | None = None) -> ExportRequest:
        """Create and queue an export for ``user_id``. Re-authentication is checked by the route.

        Raises :class:`ExportInProgress` while one is open (Req 21.6) and
        :class:`ExportUnavailable` when it cannot be queued.
        """
        uid = _uid(user_id)
        now = self.clock()
        try:
            created = await self.requests.create(uid, now)
        except ExportInProgress:
            await self._audit(
                ACTION_EXPORT_REQUESTED, "failure", actor_id=str(uid), target_id=str(uid),
                details={"reason": "export_in_progress"}, ip=ip,
            )
            raise
        try:
            await self._audit(
                ACTION_EXPORT_REQUESTED, "success", actor_id=str(uid), target_id=str(uid),
                details={"request_id": str(created.id)}, ip=ip,
            )
        except Exception:
            await self.requests.fail(created.id)  # not audited, not applied (Req 20.8)
            raise
        if self.detector is not None:
            self.detector.record_data_export(at=now)
        if self.queue is not None:
            try:
                await self.queue.enqueue(created.id)
            except Exception as exc:  # noqa: BLE001 - reported as unavailable, request marked failed
                logger.error("export could not be queued (%s)", type(exc).__name__)
                await self.requests.fail(created.id)
                await self._audit(
                    ACTION_EXPORT_FAILED, "failure", actor_id=SYSTEM_ACTOR, target_id=str(uid),
                    details={"request_id": str(created.id), "reason": "queue_unavailable"},
                )
                raise ExportUnavailable() from None
        return await self.requests.get(created.id) or created

    async def status(self, user_id: object) -> list[dict[str, Any]]:
        """The user's exports, newest first, for the privacy settings page."""
        now = self.clock()
        return [r.public(now, self.download_window) for r in await self.requests.list_for_user(_uid(user_id))]

    # -- build -----------------------------------------------------------

    async def run(self, request_id: object) -> str:
        """Build, encrypt and store the archive, then send the notice.

        Returns ``completed``, ``completed:notice_pending`` (mail failed, retry
        with :meth:`send_notice`), ``failed`` or ``skipped:<status>``.
        """
        rid = _uid(request_id)
        claimed = await self.requests.claim(rid)
        if claimed is None:
            current = await self.requests.get(rid)
            return f"skipped:{current.status if current else 'missing'}"
        uid = claimed.user_id
        key = export_file_key(rid)
        stored = False
        try:
            data = await self.data.collect(uid)
            if data.user is None:
                raise LookupError("account not found")
            history = await self.requests.list_for_user(uid)
            archive, stats = await asyncio.to_thread(
                build_archive,
                data,
                self.envelope,
                request=claimed,
                generated_at=self.clock(),
                privacy_requests=history,
                recordings=self.recordings,
                inventory=self.inventory,
                brand_assets=self.brand_assets,
            )
            blob = self.envelope.encrypt(EXPORT_CATEGORY, archive, export_aad(key))
            await asyncio.to_thread(self.storage.save, key, blob)
            stored = True
            done = await self.requests.complete(rid, key, self.clock())
            if done is None:
                raise RuntimeError("export request changed state while building")
            await self._audit(
                ACTION_EXPORT_COMPLETED, "success", actor_id=SYSTEM_ACTOR, target_id=str(uid),
                details={"request_id": str(rid), "bytes": len(blob), **stats},
            )
        except Exception as exc:  # noqa: BLE001 - recorded as a failed export
            logger.error("export build failed (%s)", type(exc).__name__)
            if stored:
                try:
                    await asyncio.to_thread(self.storage.delete, key)
                except Exception:  # noqa: BLE001
                    logger.error("partial export file could not be removed")
            await self.requests.fail(rid)
            await self._audit(
                ACTION_EXPORT_FAILED, "failure", actor_id=SYSTEM_ACTOR, target_id=str(uid),
                details={"request_id": str(rid), "error": type(exc).__name__},
            )
            return "failed"
        try:
            await self.send_notice(rid)
        except Exception:  # noqa: BLE001 - already audited; retried by the notice task
            return "completed:notice_pending"
        return "completed"

    async def send_notice(self, request_id: object) -> str:
        """Mail the PII-free "export ready" notice (Req 21.7); audited either way.

        Returns ``sent`` or ``skipped:<reason>``; raises when delivery fails.
        """
        from ddi_ai.accounts.mailer import render_message

        rid = _uid(request_id)
        request = await self.requests.get(rid)
        if request is None or not request.downloadable(self.clock(), self.download_window):
            return "skipped:not_downloadable"
        uid = str(request.user_id)
        base = {"request_id": str(rid)}
        if self.mailer is None:
            await self._audit(ACTION_EXPORT_NOTICE, "failure", actor_id=SYSTEM_ACTOR, target_id=uid,
                              details={**base, "reason": "mailer_unavailable"})
            raise ExportUnavailable("mail is not configured")
        ct = await self.data.email_ciphertext(request.user_id)
        address: str | None = None
        if ct is not None:
            try:
                address = self.envelope.decrypt_text(EMAIL_KEY, bytes(ct), aad("users", "email_ct", request.user_id))
            except DecryptionError:
                address = None
        if not address:
            await self._audit(ACTION_EXPORT_NOTICE, "failure", actor_id=SYSTEM_ACTOR, target_id=uid,
                              details={**base, "reason": "no_address"})
            return "skipped:no_address"
        expires = request.expires_at(self.download_window)
        days = max(1, int(self.download_window.total_seconds() // 86400))
        name = self.app_name if self.product_name is None else await self.product_name()
        message = render_message(
            NOTICE_TEMPLATE,
            address,
            {
                "app_name": name,
                "privacy_url": f"{self.base_url}{PRIVACY_SETTINGS_PATH}",
                "days": days,
                "expires_on": expires.astimezone(UTC).strftime("%Y-%m-%d %H:%M") if expires else "",
            },
        )
        try:
            await self.mailer.send(message)
        except Exception as exc:
            await self._audit(ACTION_EXPORT_NOTICE, "failure", actor_id=SYSTEM_ACTOR, target_id=uid,
                              details={**base, "reason": "delivery_failed", "error": type(exc).__name__})
            raise
        await self._audit(ACTION_EXPORT_NOTICE, "success", actor_id=SYSTEM_ACTOR, target_id=uid, details=base)
        return "sent"

    # -- download --------------------------------------------------------

    async def download(self, request_id: object, user_id: object, *, ip: str | None = None) -> ExportDownload:
        """The decrypted ZIP, for its owner only, within the 7-day window (Req 21.7).

        Raises :class:`ExportNotFound` (missing or someone else's),
        :class:`ExportNotReady`, :class:`ExportExpired` or
        :class:`ExportUnavailable` (file missing or not decryptable).
        """
        uid = _uid(user_id)
        now = self.clock()
        try:
            rid = _uid(request_id)
        except (ValueError, TypeError):
            rid = None
        request = await self.requests.get(rid) if rid is not None else None
        target = str(rid) if rid is not None else None

        async def refuse(reason: str, error: ExportError) -> ExportDownload:
            await self._audit(ACTION_EXPORT_DOWNLOADED, "failure", actor_id=str(uid), target_id=target,
                              details={"reason": reason}, ip=ip)
            raise error

        if request is None:
            return await refuse("not_found", ExportNotFound())
        if request.user_id != uid:
            return await refuse("not_owner", ExportNotFound())
        if request.status != "completed":
            return await refuse("not_ready", ExportNotReady())
        if not request.downloadable(now, self.download_window):
            return await refuse("expired", ExportExpired())
        key = request.file_key or export_file_key(request.id)
        try:
            blob = await asyncio.to_thread(self.storage.read_bytes, key)
            archive = self.envelope.decrypt(EXPORT_CATEGORY, blob, export_aad(key))
        except (FileNotFoundError, DecryptionError, OSError) as exc:
            logger.error("export file unavailable (%s)", type(exc).__name__)
            return await refuse("file_unavailable", ExportUnavailable())
        await self._audit(ACTION_EXPORT_DOWNLOADED, "success", actor_id=str(uid), target_id=target,
                          details={"bytes": len(archive)}, ip=ip)
        stamp = (request.completed_at or now).astimezone(UTC).strftime("%Y%m%d")
        return ExportDownload(filename=f"data-export-{stamp}.zip", content=archive)

    # -- purge -----------------------------------------------------------

    async def purge_expired(self) -> int:
        """Delete archives whose 7-day window has ended; audits one entry with the count."""
        now = self.clock()
        purged = 0
        failed = 0
        for request in await self.requests.completed_before(now - self.download_window):
            key = request.file_key or export_file_key(request.id)
            try:
                await asyncio.to_thread(self.storage.delete, key)
                await self.requests.clear_file(request.id)
                purged += 1
            except Exception as exc:  # noqa: BLE001 - the next run retries
                logger.error("expired export not purged (%s)", type(exc).__name__)
                failed += 1
        await self._audit(
            ACTION_EXPORT_PURGED, "success" if failed == 0 else "failure", actor_id=SYSTEM_ACTOR, target_id=None,
            details={"purged": purged, "failed": failed},
        )
        return purged


# ==================================================================== Celery

_service_override: ExportService | None = None


def set_export_service(service: ExportService | None) -> None:
    """Use ``service`` for tasks in this process (eager tests); ``None`` restores the DB-backed one."""
    global _service_override
    _service_override = service


class _UnavailableMailer:
    def __init__(self, reason: str) -> None:
        self.reason = reason

    async def send(self, message: Any) -> None:
        from ddi_ai.accounts.mailer import MailerUnavailable

        raise MailerUnavailable(self.reason)


async def _run_with_db(job: Callable[[ExportService], Awaitable[Any]]) -> Any:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from ddi_ai.accounts.mailer import MailerUnavailable, build_mailer
    from ddi_ai.branding.names import worker_product_name
    from ddi_ai.config.loader import load_config
    from ddi_ai.config.settings import get_settings
    from ddi_ai.db.session import to_sqlalchemy_url
    from ddi_ai.security.audit import AuditLog
    from ddi_ai.storage.files import get_storage
    from ddi_ai.voice_engine.encryption import VoiceVault
    from ddi_ai.workers.auth_mail import base_url_from_config
    from ddi_ai.workers.billing import load_billing_envelope

    config = load_config()
    try:
        mailer: Any = build_mailer(config)
    except MailerUnavailable as exc:
        logger.error("export notice mail not configured (%s); attempts will fail and stay audited", exc)
        mailer = _UnavailableMailer(str(exc))
    # One engine per job: each Celery task runs its own event loop (asyncio.run).
    engine = create_async_engine(to_sqlalchemy_url(get_settings().database_url, async_=True), poolclass=NullPool)
    try:
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        log = AuditLog()

        async def audit(entry: AuditEntry) -> None:
            async with maker() as session, session.begin():
                await log.append(session, entry)

        envelope = await load_billing_envelope(maker, ENVELOPE_CATEGORIES, kek=config.secrets.ddi_data_kek)
        storage = get_storage()
        service = ExportService(
            SqlExportRequestStore(maker),
            SqlExportDataSource(maker),
            storage,
            envelope,
            audit=audit,
            mailer=mailer,
            recordings=VoiceVault(storage, envelope),
            app_name=config.app.name,
            product_name=worker_product_name(config, maker),
            base_url=base_url_from_config(config),
        )
        return await job(service)
    finally:
        await engine.dispose()


def run_export_job_sync(job: Callable[[ExportService], Awaitable[Any]]) -> Any:
    """Run ``job(service)`` from a synchronous caller (Celery task body)."""
    if _service_override is not None:
        return asyncio.run(job(_service_override))
    return asyncio.run(_run_with_db(job))


def register_privacy_export_task(app: Celery) -> dict[str, Any]:
    """Define :data:`BUILD_TASK_NAME` and :data:`NOTICE_TASK_NAME` on ``app`` (wired by task 13.8)."""

    @app.task(name=NOTICE_TASK_NAME, bind=True, max_retries=NOTICE_MAX_RETRIES)
    def export_notice(self: Any, request_id: str) -> str:
        try:
            return str(run_export_job_sync(lambda service: service.send_notice(request_id)))
        except Exception as exc:  # noqa: BLE001 - audited by send_notice
            logger.warning("export notice not delivered (%s); retrying", type(exc).__name__)
            raise self.retry(exc=exc, countdown=NOTICE_RETRY_DELAY_S) from exc

    @app.task(name=BUILD_TASK_NAME)
    def build_export(request_id: str) -> str:
        outcome = str(run_export_job_sync(lambda service: service.run(request_id)))
        if outcome == "completed:notice_pending":
            export_notice.apply_async(args=[request_id], countdown=NOTICE_RETRY_DELAY_S)
        logger.info("export task: %s", outcome)
        return outcome

    return {BUILD_TASK_NAME: build_export, NOTICE_TASK_NAME: export_notice}
