"""Account deletion and its step runner (paid-access task 13.4; Req 21.2-21.5, 21.8).

Request (:meth:`DeletionService.request_deletion`)
    The route (task 13.7) calls this after a fresh re-authentication and the
    "irreversible" confirmation. In one transaction the store creates the
    ``privacy_requests`` row (kind ``deletion``), one ``deletion_steps`` row per
    step, sets ``users.deletion_state = 'pending'`` and appends a
    ``privacy.deletion_requested`` Audit_Log entry. Then the Security_Event runs
    (``security_epoch`` bump and every Session revoked, Req 18.5, 21.8): pass
    :meth:`AuthService.security_event` or :func:`revoke_sessions_via` for a bare
    :class:`~ddi_ai.accounts.sessions.SessionManager`. While the state is
    ``pending`` the Auth_Service refuses sign-in (``Account.can_sign_in``) and the
    Access_Gate refuses every route. A second request while one is open returns
    the open request; the Security_Event runs again (revocation is idempotent).

Steps, in order (:data:`DELETION_STEPS`, the CHECK of migration 0008)
    ``cancel_subscriptions``
        Each subscription id is decrypted from ``purchases.subscription_ct`` and
        cancelled immediately at the Payment_Provider (no further charges). After
        each success ``subscription_ct`` is cleared and the local subscription
        marked ``canceled``, so a rerun does not call the provider again. A
        provider "not found" answer counts as already cancelled.
    ``delete_voice_provider``
        ``delete_voice`` at every provider holding one of the user's voices, then
        ``provider_voice_id`` is cleared. A provider with no configured client
        fails the step (deletion cannot be confirmed).
    ``delete_media``
        Voice recordings under ``voice/profiles/<profile id>`` (through the
        :class:`~ddi_ai.voice_engine.encryption.VoiceVault`, which removes the
        ``.enc`` and any legacy plaintext copy), export archives
        (``privacy_requests.file_key``), Custom_Course media under
        ``courses/<slug>`` and the user's Brand_Asset files
        (``brand_assets.storage_key`` of ``owner_kind = 'user'`` rows).
    ``delete_rows``
        One transaction: assistant conversations, support requests, Sessions,
        auth tokens, MFA recovery codes, legal acceptances, preferences,
        Entitlements, Credit_Ledger (under ``ddi.ledger_erase``), credit account,
        program run billing, cost usage, subscriptions, voice profiles,
        Custom_Courses and their listings, other privacy requests, and the seven
        user-scoped tables of migration 0012 (:data:`BRANDING_AND_LEARNING_TABLES`:
        User_Branding_Override, the user's Brand_Asset rows, Lesson_Completions,
        Learning_Events, Saved_List, goals and completion dates; Req 15.9, 17.8), and the
        user's ``practice_exam_runs`` rows (migration 0013).
        The user's id is cleared from ``brand_assets.uploaded_by`` and
        ``org_branding.updated_by``. The ``users``
        row stays as a tombstone (it carries the deletion state, the address for
        the confirmation and the FK of the open request); its name, MFA secret,
        Payment_Provider customer id and password hash are cleared.
    ``pseudonymise_financial``
        Each ``purchases`` row is copied to ``pseudonym_financial`` under a random
        ``pseudonym_id`` (new per account, stored nowhere else, never audited) and
        deleted (Req 21.3).
    ``confirm_email``
        The confirmation mail (no PII other than the recipient address). At most
        :data:`CONFIRM_EMAIL_MAX_ATTEMPTS` attempts, :data:`CONFIRM_EMAIL_RETRY`
        apart, all within 24 hours. After the last failed attempt the step ends
        ``failed`` (terminal) and the runner continues (Req 21.4).
    ``erase_email``
        ``email_ct`` and ``email_hmac`` are cleared (there is no plaintext
        column, migration 0011).

    When every step is done the request is ``completed`` and the account's
    ``deletion_state`` becomes ``completed`` (``privacy.deletion_completed``).

Runner (:meth:`DeletionService.run`, :meth:`DeletionService.run_due`)
    Steps run strictly in order: a step that is not done stops the run, so later
    steps keep the data they depend on (subscription ids, provider voice ids,
    the address). A step is claimed (``in_progress``) with a compare-and-set, so
    two workers never run the same step; a claim older than :data:`STEP_LEASE`
    (a crashed worker) can be taken over. Every attempt writes a
    ``privacy.deletion_step`` Audit_Log entry with the step, attempt number and
    outcome (Req 21.5). The entry is written before the step row is updated, so
    a step whose entry cannot be written stays claimed and is retried after the
    lease, which is safe because every step is idempotent.

    A failed step is retried after ``min(15 min * 2^(attempt-1), 24 h)``, so at
    least once every 24 hours. Admins get a ``privacy_deletion_step_failed``
    alert after the first failure and again whenever 24 hours have passed since
    the last one while the step is still incomplete; :meth:`run` also checks
    this for a failed step that is not yet due, so the daily alert does not
    depend on the retry timing. The account stays ``pending`` meanwhile.

    :meth:`run_due` runs every open deletion request; :func:`run_due_blocking` is
    the synchronous, JSON-returning entry point for the Celery task (task 13.8).

Stores
    :class:`DeletionStore` (requests and steps: :class:`InMemoryDeletionStore`,
    :class:`SqlDeletionStore`) and :class:`AccountDataStore` (the user's data:
    :class:`InMemoryAccountData`, :class:`SqlAccountData`).

Not covered here: raw voice uploads under ``voice/uploads/`` are not linked to
an account and are purged by the retention job (parent Req 11.15).
"""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import logging
import re
import threading
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from ddi_ai.accounts.mailer import MailerUnavailable, MailMessage
from ddi_ai.config.schema import DEFAULT_APP_NAME
from ddi_ai.security.audit import AuditEntry
from ddi_ai.security.crypto import aad

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.accounts.service import InMemoryAccountStore
    from ddi_ai.accounts.sessions import SessionManager
    from ddi_ai.billing.stripe_client import StripeGateway
    from ddi_ai.branding.names import ProductNameSource
    from ddi_ai.security.crypto import Envelope
    from ddi_ai.storage.files import FileStorage
    from ddi_ai.voice_engine.encryption import VoiceVault

__all__ = [
    "ACTION_DELETION_COMPLETED",
    "ACTION_DELETION_REQUESTED",
    "ACTION_DELETION_STEP",
    "ALERT_INTERVAL",
    "ALERT_KIND_STEP_FAILED",
    "BRANDING_AND_LEARNING_TABLES",
    "CONFIRM_EMAIL_MAX_ATTEMPTS",
    "CONFIRM_EMAIL_RETRY",
    "DELETION_STEPS",
    "EXTERNAL_STEPS",
    "RETRY_BASE",
    "RETRY_MAX",
    "SECURITY_EVENT_ACCOUNT_DELETION",
    "STEP_LEASE",
    "AccountDataStore",
    "DeletionRejected",
    "DeletionRequest",
    "DeletionService",
    "DeletionStepError",
    "DeletionStore",
    "FinancialRecord",
    "InMemoryAccountData",
    "InMemoryDeletionStore",
    "MediaRefs",
    "ProviderVoice",
    "PseudonymousRecord",
    "RunResult",
    "SqlAccountData",
    "SqlDeletionStore",
    "StepState",
    "SubscriptionRef",
    "build_confirmation",
    "is_brand_asset_key",
    "retry_delay",
    "revoke_sessions_via",
    "run_due_blocking",
]

logger = logging.getLogger(__name__)

# Same order and names as ddi_ai.db.tables.DELETION_STEPS (CHECK of migration 0008).
DELETION_STEPS: tuple[str, ...] = (
    "cancel_subscriptions",
    "delete_voice_provider",
    "delete_media",
    "delete_rows",
    "pseudonymise_financial",
    "confirm_email",
    "erase_email",
)
EXTERNAL_STEPS = frozenset({"cancel_subscriptions", "delete_voice_provider"})
STEP_CONFIRM_EMAIL = "confirm_email"

ACTION_DELETION_REQUESTED = "privacy.deletion_requested"
ACTION_DELETION_STEP = "privacy.deletion_step"
ACTION_DELETION_COMPLETED = "privacy.deletion_completed"
ALERT_KIND_STEP_FAILED = "privacy_deletion_step_failed"
SECURITY_EVENT_ACCOUNT_DELETION = "account_deletion"
SYSTEM_ACTOR = "system"

RETRY_BASE = timedelta(minutes=15)
RETRY_MAX = timedelta(hours=24)  # "at least once every 24 hours" (Req 21.5)
ALERT_INTERVAL = timedelta(hours=24)  # daily Admin alert while a step stays incomplete
STEP_LEASE = timedelta(minutes=30)  # a claim older than this was left by a crashed worker
CONFIRM_EMAIL_MAX_ATTEMPTS = 3  # Req 21.4
# Wait after failed attempt 1 and 2: all three attempts fall within 24 hours.
CONFIRM_EMAIL_RETRY: tuple[timedelta, ...] = (timedelta(minutes=15), timedelta(hours=2))

REQUEST_OPEN_STATUSES = ("pending", "in_progress")
SUBSCRIPTION_ENDED_STATUSES = frozenset({"canceled", "incomplete_expired"})
PAYMENT_KEY_CATEGORY = "payment"  # purchases.customer_ct / subscription_ct
EMAIL_KEY_CATEGORY = "email"  # users.email_ct
UNUSABLE_PASSWORD_HASH = "!deleted"  # not a PHC string: argon2 verification always fails
MAX_ERROR_LENGTH = 300
RUN_DUE_LIMIT = 100

_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

# The user-scoped tables of luim-rebrand-and-custom-branding (migration 0012, the seven
# listed first) and of the practice exam feature (migration 0013) that ``delete_rows`` empties
# for the user (brand_assets: the rows of owner_kind 'user').
BRANDING_AND_LEARNING_TABLES: tuple[str, ...] = (
    "user_branding_override",
    "brand_assets",
    "lesson_completions",
    "learning_events",
    "saved_courses",
    "learner_goals",
    "course_completions",
    "practice_exam_runs",
)
# ddi_ai.branding.assets.storage_key: branding/assets/<uuid>.<ext>
_BRAND_ASSET_KEY_RE = re.compile(
    r"branding/assets/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.(?:png|jpg|jpeg|webp)"
)


def is_brand_asset_key(key: object) -> bool:
    """A Brand_Asset storage key (``branding/assets/<uuid>.<ext>``); nothing else is deleted as one."""
    return isinstance(key, str) and _BRAND_ASSET_KEY_RE.fullmatch(key) is not None

Clock = Callable[[], datetime]
AuditSink = Callable[[AuditEntry], Awaitable[Any]]
SecurityEvent = Callable[[uuid.UUID, str], Awaitable[Any]]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _as_uuid(value: object, name: str = "id") -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        raise ValueError(f"{name} is not a valid UUID") from None


def _safe_ip(value: object) -> str | None:
    """Canonical IP text for the Audit_Log, or None (e.g. a test client's ``"testclient"``)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def _safe_error(exc: BaseException) -> str:
    """Exception class and message with email addresses removed, truncated (``last_error``, audit)."""
    message = _EMAIL_RE.sub("[email redacted]", " ".join(str(exc).split()))
    text = f"{type(exc).__name__}: {message}" if message else type(exc).__name__
    return text[:MAX_ERROR_LENGTH]


def retry_delay(attempt: int, *, base: timedelta = RETRY_BASE, cap: timedelta = RETRY_MAX) -> timedelta:
    """Wait after failed attempt ``attempt`` (1-based): ``base * 2^(attempt-1)``, at most ``cap``."""
    if attempt < 1:
        raise ValueError("attempt starts at 1")
    exponent = min(attempt - 1, 32)  # 2^32 * 15 min is far past any cap
    return min(base * (2**exponent), cap)


# =================================================================== errors


class DeletionRejected(Exception):
    """No deletion can be started for this account (unknown or already deleted)."""


class DeletionStepError(RuntimeError):
    """A step could not do its work (missing collaborator, provider without client, ...)."""


# =================================================================== records


@dataclass(frozen=True)
class DeletionRequest:
    id: uuid.UUID
    user_id: uuid.UUID
    status: str  # pending | in_progress | completed | failed
    requested_at: datetime
    completed_at: datetime | None = None

    @property
    def is_open(self) -> bool:
        return self.status in REQUEST_OPEN_STATUSES

    def public(self) -> dict[str, Any]:
        """Status view for the privacy settings page (Req 21.6); ids and times only."""
        return {
            "id": str(self.id),
            "kind": "deletion",
            "status": self.status,
            "requested_at": self.requested_at.isoformat(),
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
        }


@dataclass(frozen=True)
class StepState:
    """One ``deletion_steps`` row."""

    request_id: uuid.UUID
    step: str
    status: str = "pending"  # pending | in_progress | succeeded | failed
    attempts: int = 0
    next_attempt_at: datetime | None = None
    last_error: str | None = None
    last_alert_at: datetime | None = None
    completed_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def done(self) -> bool:
        """Succeeded, or the confirmation mail used all its attempts (Req 21.4)."""
        if self.status == "succeeded":
            return True
        return (
            self.step == STEP_CONFIRM_EMAIL
            and self.status == "failed"
            and self.attempts >= CONFIRM_EMAIL_MAX_ATTEMPTS
        )

    def claimable(self, now: datetime, lease: timedelta = STEP_LEASE) -> bool:
        if self.done:
            return False
        if self.status == "in_progress":
            return self.updated_at is None or self.updated_at <= now - lease
        return self.next_attempt_at is None or self.next_attempt_at <= now


@dataclass(frozen=True)
class SubscriptionRef:
    """A subscription to cancel: ``ref`` is the purchase id; the provider id stays out of ``repr``."""

    ref: str
    subscription_id: str = field(repr=False)


@dataclass(frozen=True)
class ProviderVoice:
    profile_id: uuid.UUID
    provider: str
    voice_id: str = field(repr=False)


@dataclass(frozen=True)
class MediaRefs:
    """Storage locations of the user's media."""

    voice_prefixes: tuple[str, ...] = ()  # through the VoiceVault
    file_prefixes: tuple[str, ...] = ()  # Custom_Course media
    file_keys: tuple[str, ...] = ()  # export archives

    @property
    def empty(self) -> bool:
        return not (self.voice_prefixes or self.file_prefixes or self.file_keys)


@dataclass(frozen=True)
class FinancialRecord:
    """The ``purchases`` columns the pseudonymisation keeps (provider ids are not copied)."""

    id: uuid.UUID
    plan_id: str
    plan_type: str
    amount: Decimal
    currency: str
    status: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class PseudonymousRecord:
    """One ``pseudonym_financial`` row: no user, purchase, session or provider id."""

    id: uuid.UUID
    pseudonym_id: uuid.UUID
    plan_id: str
    plan_type: str
    amount: Decimal
    currency: str
    status: str
    occurred_at: datetime
    status_changed_at: datetime
    moved_at: datetime


@dataclass(frozen=True)
class RunResult:
    """Outcome of one :meth:`DeletionService.run` call."""

    request_id: uuid.UUID
    completed: bool
    attempted: tuple[str, ...] = ()  # steps attempted in this run, in order
    blocked_on: str | None = None  # first step that is not done
    next_attempt_at: datetime | None = None

    def summary(self) -> dict[str, Any]:
        return {
            "request_id": str(self.request_id),
            "completed": self.completed,
            "attempted": list(self.attempted),
            "blocked_on": self.blocked_on,
            "next_attempt_at": None if self.next_attempt_at is None else self.next_attempt_at.isoformat(),
        }


# =================================================================== ports


@runtime_checkable
class DeletionStore(Protocol):
    """Deletion requests and their steps. Every method is atomic."""

    async def start(
        self, user_id: uuid.UUID, *, request_id: uuid.UUID, now: datetime, audit: AuditEntry
    ) -> tuple[DeletionRequest, bool] | None:
        """Create the request, its steps and ``deletion_state = 'pending'`` with ``audit``, atomically.

        Returns ``(open request, False)`` when one exists (nothing written) and
        ``None`` for an unknown or already deleted account.
        """
        ...

    async def get_request(self, request_id: uuid.UUID) -> DeletionRequest | None: ...

    async def open_requests(self, limit: int) -> list[uuid.UUID]:
        """Ids of open deletion requests, oldest first."""
        ...

    async def list_steps(self, request_id: uuid.UUID) -> list[StepState]: ...

    async def mark_in_progress(self, request_id: uuid.UUID, now: datetime) -> None:
        """``pending`` -> ``in_progress`` (no change otherwise)."""
        ...

    async def claim_step(
        self, request_id: uuid.UUID, step: str, *, now: datetime, lease: timedelta
    ) -> StepState | None:
        """Set the step ``in_progress`` if it is claimable (see :meth:`StepState.claimable`); else ``None``."""
        ...

    async def save_step(self, state: StepState) -> None: ...

    async def complete(self, request: DeletionRequest, *, now: datetime, audit: AuditEntry) -> None:
        """Request ``completed`` and ``deletion_state = 'completed'`` with ``audit``, atomically."""
        ...

    async def audit(self, entry: AuditEntry) -> None:
        """Append one Audit_Log entry in its own transaction."""
        ...


@runtime_checkable
class AccountDataStore(Protocol):
    """The deleted account's data. Every method is idempotent."""

    async def subscription_ids(self, user_id: uuid.UUID) -> list[SubscriptionRef]:
        """Subscriptions not yet cancelled by this deletion (and not already ended)."""
        ...

    async def mark_subscription_cancelled(self, user_id: uuid.UUID, ref: str) -> None: ...

    async def provider_voices(self, user_id: uuid.UUID) -> list[ProviderVoice]: ...

    async def mark_provider_voice_deleted(self, user_id: uuid.UUID, profile_id: uuid.UUID) -> None: ...

    async def media(self, user_id: uuid.UUID) -> MediaRefs: ...

    async def delete_rows(self, user_id: uuid.UUID, *, keep_request_id: uuid.UUID) -> dict[str, int]:
        """Delete the user's rows (see the module docstring); returns the count per table."""
        ...

    async def pseudonymise_financial(self, user_id: uuid.UUID, *, pseudonym_id: uuid.UUID, now: datetime) -> int:
        """Move the user's purchases to ``pseudonym_financial``; returns the count moved."""
        ...

    async def email_address(self, user_id: uuid.UUID) -> str | None: ...

    async def erase_email(self, user_id: uuid.UUID) -> None: ...


class VoiceDeleter(Protocol):
    async def delete_voice(self, voice_id: str) -> None: ...


class AlertSink(Protocol):
    async def send_alert(self, kind: str, payload: Mapping[str, Any]) -> Any: ...


class Mailer(Protocol):
    async def send(self, message: MailMessage) -> None: ...


def revoke_sessions_via(sessions: SessionManager) -> SecurityEvent:
    """:data:`SecurityEvent` over a bare SessionManager (``AuthService.security_event`` also audits the event)."""

    async def event(user_id: uuid.UUID, kind: str) -> Any:
        return await sessions.revoke_all(user_id, reason=kind, actor_id=str(user_id))

    return event


# =================================================================== service


def build_confirmation(to: str, *, app_name: str) -> MailMessage:
    """Deletion confirmation: the recipient address is the only personal data in it."""
    name = " ".join(app_name.split()) or DEFAULT_APP_NAME
    body = (
        f"Your {name} account has been deleted.\n\n"
        "Your profile, courses you created, voice recordings, assistant conversations and sessions "
        "have been removed, and any subscription has been cancelled. Payment records that the law "
        "requires us to keep are held under a pseudonymous id that is not linked to you.\n\n"
        "This email address is now being removed from our systems as well. "
        "No further action is needed.\n"
    )
    return MailMessage(to=to, subject=f"Your {name} account has been deleted", body=body)


class DeletionService:
    """Starts account deletions and runs their steps (see the module docstring).

    Collaborators that a step does not need may be ``None``; a step that needs a
    missing one fails (and is retried and alerted) only when there is work for it.
    """

    def __init__(
        self,
        store: DeletionStore,
        data: AccountDataStore,
        *,
        security_event: SecurityEvent,
        gateway: StripeGateway | None = None,
        voice_providers: Mapping[str, VoiceDeleter] | None = None,
        storage: FileStorage | None = None,
        vault: VoiceVault | None = None,
        mailer: Mailer | None = None,
        alerts: AlertSink | None = None,
        app_name: str = DEFAULT_APP_NAME,
        product_name: ProductNameSource | None = None,
        clock: Clock = _utc_now,
        retry_base: timedelta = RETRY_BASE,
        retry_max: timedelta = RETRY_MAX,
        lease: timedelta = STEP_LEASE,
    ) -> None:
        if retry_max > RETRY_MAX:
            raise ValueError("retry_max must be at most 24 hours (Req 21.5)")
        if retry_base <= timedelta(0) or retry_max < retry_base:
            raise ValueError("retry_base must be positive and at most retry_max")
        self.store = store
        self.data = data
        self.security_event = security_event
        self.gateway = gateway
        self.voice_providers = dict(voice_providers or {})
        self.storage = storage
        self.vault = vault
        self.mailer = mailer
        self.alerts = alerts
        self.app_name = app_name
        # Org-resolved Product_Name for the confirmation mail (Req 1.7); app_name when absent.
        self.product_name = product_name
        self.clock = clock
        self.retry_base = retry_base
        self.retry_max = retry_max
        self.lease = lease

    def _now(self, now: datetime | None = None) -> datetime:
        value = now if now is not None else self.clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return value.astimezone(UTC)

    # ---------------------------------------------------------------- request

    async def request_deletion(
        self, user_id: object, *, actor_id: object | None = None, ip: str | None = None
    ) -> DeletionRequest:
        """Record the request, mark the account pending and raise the Security_Event (Req 21.2, 21.8).

        Raises :class:`DeletionRejected` for an unknown or already deleted account.
        """
        uid = _as_uuid(user_id, "user_id")
        now = self._now()
        request_id = uuid.uuid4()
        entry = AuditEntry(
            action=ACTION_DELETION_REQUESTED,
            outcome="success",
            actor_id=str(actor_id) if actor_id is not None else str(uid),
            target_id=str(uid),
            source_ip=_safe_ip(ip),
            details={"request_id": str(request_id), "steps": list(DELETION_STEPS)},
            ts=now,
        )
        started = await self.store.start(uid, request_id=request_id, now=now, audit=entry)
        if started is None:
            raise DeletionRejected("no account to delete")
        request, _created = started
        await self.security_event(uid, SECURITY_EVENT_ACCOUNT_DELETION)
        return request

    async def status(self, user_id: object) -> list[dict[str, Any]]:
        """The user's deletion requests, newest first (task 13.7, Req 21.6).

        Uses the store's ``list_for_user`` (both stores here have it); a store
        without it yields an empty list.
        """
        uid = _as_uuid(user_id, "user_id")
        lister = getattr(self.store, "list_for_user", None)
        if lister is None:
            return []
        return [r.public() for r in await lister(uid)]

    # ---------------------------------------------------------------- runner

    async def run_due(self, now: datetime | None = None, *, limit: int = RUN_DUE_LIMIT) -> list[RunResult]:
        """Run every open deletion request (beat task). One failing request does not stop the others."""
        results: list[RunResult] = []
        for request_id in await self.store.open_requests(limit):
            try:
                results.append(await self.run(request_id, now=now))
            except Exception as exc:  # noqa: BLE001 - next request; this one is retried next tick
                logger.error("deletion request %s not run (%s)", request_id, type(exc).__name__)
        return results

    async def run(self, request_id: object, *, now: datetime | None = None) -> RunResult:
        """Attempt the due steps of one request in order; stop at the first step that is not done."""
        rid = _as_uuid(request_id, "request_id")
        at = self._now(now)
        request = await self.store.get_request(rid)
        if request is None:
            raise LookupError("unknown deletion request")
        if not request.is_open:
            return RunResult(rid, completed=request.status == "completed")
        if request.status == "pending":
            await self.store.mark_in_progress(rid, at)
        states = {s.step: s for s in await self.store.list_steps(rid)}
        attempted: list[str] = []
        for step in DELETION_STEPS:
            state = states.get(step)
            if state is None:
                raise LookupError(f"deletion step {step} is missing")
            if state.done:
                continue
            if not state.claimable(at, self.lease):
                await self._alert_if_overdue(request, state, at)
                return RunResult(rid, False, tuple(attempted), step, state.next_attempt_at)
            claimed = await self.store.claim_step(rid, step, now=at, lease=self.lease)
            if claimed is None:  # another worker has it
                return RunResult(rid, False, tuple(attempted), step, state.next_attempt_at)
            attempted.append(step)
            result = await self._attempt(request, claimed, at)
            if not result.done:
                return RunResult(rid, False, tuple(attempted), step, result.next_attempt_at)
        await self.store.complete(
            request,
            now=at,
            audit=AuditEntry(
                action=ACTION_DELETION_COMPLETED,
                outcome="success",
                actor_id=SYSTEM_ACTOR,
                target_id=str(request.user_id),
                details={"request_id": str(rid)},
                ts=at,
            ),
        )
        return RunResult(rid, True, tuple(attempted))

    async def _attempt(self, request: DeletionRequest, state: StepState, now: datetime) -> StepState:
        attempt = state.attempts + 1
        base = {"request_id": str(request.id), "step": state.step, "attempt": attempt}
        try:
            details = await self.execute(state.step, request, now=now)
        except Exception as exc:  # noqa: BLE001 - every failure is recorded and retried
            return await self._failed(request, state, attempt, exc, base, now)
        await self.store.audit(
            AuditEntry(
                action=ACTION_DELETION_STEP, outcome="success", actor_id=SYSTEM_ACTOR,
                target_id=str(request.user_id), details={**base, **details}, ts=now,
            )
        )
        done = replace(
            state, status="succeeded", attempts=attempt, next_attempt_at=None, last_error=None,
            completed_at=now, updated_at=now,
        )
        await self.store.save_step(done)
        return done

    async def _failed(
        self,
        request: DeletionRequest,
        state: StepState,
        attempt: int,
        exc: Exception,
        base: Mapping[str, Any],
        now: datetime,
    ) -> StepState:
        error = _safe_error(exc)
        logger.warning("deletion %s step %s attempt %d failed (%s)", request.id, state.step, attempt, type(exc).__name__)
        if state.step == STEP_CONFIRM_EMAIL:
            final = attempt >= CONFIRM_EMAIL_MAX_ATTEMPTS
            wait = CONFIRM_EMAIL_RETRY[min(attempt, len(CONFIRM_EMAIL_RETRY)) - 1]
            next_at = None if final else now + wait
            await self.store.audit(
                AuditEntry(
                    action=ACTION_DELETION_STEP, outcome="failure", actor_id=SYSTEM_ACTOR,
                    target_id=str(request.user_id),
                    details={**base, "error": error, "max_attempts": CONFIRM_EMAIL_MAX_ATTEMPTS, "final": final},
                    ts=now,
                )
            )
            failed = replace(
                state, status="failed", attempts=attempt, next_attempt_at=next_at, last_error=error,
                completed_at=now if final else None, updated_at=now,
            )
            await self.store.save_step(failed)
            return failed

        next_at = now + retry_delay(attempt, base=self.retry_base, cap=self.retry_max)
        await self.store.audit(
            AuditEntry(
                action=ACTION_DELETION_STEP, outcome="failure", actor_id=SYSTEM_ACTOR,
                target_id=str(request.user_id),
                details={**base, "error": error, "next_attempt_at": next_at.isoformat()},
                ts=now,
            )
        )
        failed = replace(
            state, status="failed", attempts=attempt, next_attempt_at=next_at, last_error=error, updated_at=now,
        )
        if self._alert_due(failed, now) and await self._send_alert(request, failed, now):
            failed = replace(failed, last_alert_at=now)
        await self.store.save_step(failed)
        return failed

    @staticmethod
    def _alert_due(state: StepState, now: datetime) -> bool:
        return state.last_alert_at is None or now - state.last_alert_at >= ALERT_INTERVAL

    async def _alert_if_overdue(self, request: DeletionRequest, state: StepState, now: datetime) -> None:
        """Daily alert for a failed step waiting for its next attempt."""
        if state.status != "failed" or state.step == STEP_CONFIRM_EMAIL or not self._alert_due(state, now):
            return
        if await self._send_alert(request, state, now):
            await self.store.save_step(replace(state, last_alert_at=now))

    async def _send_alert(self, request: DeletionRequest, state: StepState, now: datetime) -> bool:
        if self.alerts is None:
            logger.error("deletion %s step %s failing and no alert sink is configured", request.id, state.step)
            return False
        payload = {
            "request_id": str(request.id),
            "user_id": str(request.user_id),
            "step": state.step,
            "attempts": state.attempts,
            "error": state.last_error or "",
            "last_attempt_at": (state.updated_at or now).isoformat(),
            "next_attempt_at": None if state.next_attempt_at is None else state.next_attempt_at.isoformat(),
        }
        try:
            result = self.alerts.send_alert(ALERT_KIND_STEP_FAILED, payload)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:  # noqa: BLE001 - retried with the next run
            logger.error("deletion %s step %s alert not sent (%s)", request.id, state.step, type(exc).__name__)
            return False
        return True

    # ---------------------------------------------------------------- steps

    async def execute(self, step: str, request: DeletionRequest, *, now: datetime | None = None) -> dict[str, Any]:
        """Do one step's work (idempotent) and return PII-free counts for the audit entry."""
        at = self._now(now)
        uid = request.user_id
        if step == "cancel_subscriptions":
            return await self._cancel_subscriptions(uid)
        if step == "delete_voice_provider":
            return await self._delete_provider_voices(uid)
        if step == "delete_media":
            return await self._delete_media(uid)
        if step == "delete_rows":
            counts = await self.data.delete_rows(uid, keep_request_id=request.id)
            return {"rows": {k: int(v) for k, v in sorted(counts.items())}}
        if step == "pseudonymise_financial":
            # The pseudonym id is never logged or audited: it would link the records back to the user.
            moved = await self.data.pseudonymise_financial(uid, pseudonym_id=uuid.uuid4(), now=at)
            return {"moved": int(moved)}
        if step == STEP_CONFIRM_EMAIL:
            return await self._confirm(uid)
        if step == "erase_email":
            await self.data.erase_email(uid)
            return {}
        raise ValueError(f"unknown deletion step {step!r}")

    async def _cancel_subscriptions(self, user_id: uuid.UUID) -> dict[str, Any]:
        refs = await self.data.subscription_ids(user_id)
        if refs and self.gateway is None:
            raise DeletionStepError("no payment provider client configured")
        cancelled = already_gone = 0
        for ref in refs:
            assert self.gateway is not None
            try:
                await asyncio.to_thread(self.gateway.cancel_subscription, ref.subscription_id, False)
                cancelled += 1
            except Exception as exc:
                if getattr(exc, "http_status", None) == 404 or getattr(exc, "code", None) == "resource_missing":
                    already_gone += 1
                else:
                    raise
            await self.data.mark_subscription_cancelled(user_id, ref.ref)
        return {"cancelled": cancelled, "already_gone": already_gone}

    async def _delete_provider_voices(self, user_id: uuid.UUID) -> dict[str, Any]:
        voices = await self.data.provider_voices(user_id)
        deleted = 0
        for voice in voices:
            client = self.voice_providers.get(voice.provider)
            if client is None:
                raise DeletionStepError(f"no client configured for voice provider {voice.provider}")
            await client.delete_voice(voice.voice_id)
            await self.data.mark_provider_voice_deleted(user_id, voice.profile_id)
            deleted += 1
        return {"deleted": deleted, "providers": sorted({v.provider for v in voices})}

    async def _delete_media(self, user_id: uuid.UUID) -> dict[str, Any]:
        refs = await self.data.media(user_id)
        if refs.empty:
            return {"files": 0}
        if self.storage is None and self.vault is None:
            raise DeletionStepError("no file storage configured")
        files = 0
        for prefix in refs.voice_prefixes:
            if self.vault is not None:
                for key in self.vault.list(prefix):
                    files += int(self.vault.delete(key))
            else:
                files += self._delete_prefix(prefix)
        for prefix in refs.file_prefixes:
            files += self._delete_prefix(prefix)
        for key in refs.file_keys:
            files += int(self._storage().delete(key))
        return {"files": files}

    def _storage(self) -> FileStorage:
        storage = self.storage if self.storage is not None else getattr(self.vault, "storage", None)
        if storage is None:
            raise DeletionStepError("no file storage configured")
        return storage

    def _delete_prefix(self, prefix: str) -> int:
        storage = self._storage()
        return sum(int(storage.delete(key)) for key in storage.list(prefix))

    async def _confirm(self, user_id: uuid.UUID) -> dict[str, Any]:
        address = await self.data.email_address(user_id)
        if not address:
            return {"sent": False, "reason": "no_address"}
        if self.mailer is None:
            raise MailerUnavailable("no mailer configured")
        name = self.app_name if self.product_name is None else await self.product_name()
        await self.mailer.send(build_confirmation(address, app_name=name))
        return {"sent": True}


def run_due_blocking(service: DeletionService, *, limit: int = RUN_DUE_LIMIT) -> dict[str, Any]:
    """Synchronous entry point for the Celery task (task 13.8): run all open requests, return a summary."""
    results = asyncio.run(service.run_due(limit=limit))
    return {
        "requests": len(results),
        "completed": sum(1 for r in results if r.completed),
        "results": [r.summary() for r in results],
    }


# =================================================================== in-memory stores


class InMemoryDeletionStore:
    """:class:`DeletionStore` in memory.

    With ``accounts`` the account's ``deletion_state`` is kept on the
    :class:`~ddi_ai.accounts.service.InMemoryAccountStore` (so sign-in and
    re-authentication see it); otherwise in :attr:`deletion_state`. ``audit``
    is called before a change is applied, so a failing write changes nothing.
    """

    def __init__(self, *, accounts: InMemoryAccountStore | None = None, audit: AuditSink | None = None) -> None:
        self.accounts = accounts
        self.audit_sink = audit
        self.requests: dict[uuid.UUID, DeletionRequest] = {}
        self.steps: dict[tuple[uuid.UUID, str], StepState] = {}
        self.deletion_state: dict[uuid.UUID, str] = {}
        self._lock = asyncio.Lock()

    async def _write(self, entry: AuditEntry) -> None:
        if self.audit_sink is None:
            raise RuntimeError("InMemoryDeletionStore needs an audit sink")
        await self.audit_sink(entry)

    def _state_of(self, user_id: uuid.UUID) -> tuple[bool, str | None]:
        if self.accounts is None:
            return True, self.deletion_state.get(user_id)
        account = self.accounts.accounts.get(user_id)
        return account is not None, None if account is None else account.deletion_state

    def _set_state(self, user_id: uuid.UUID, value: str) -> None:
        if self.accounts is None:
            self.deletion_state[user_id] = value
            return
        account = self.accounts.accounts.get(user_id)
        if account is not None:
            self.accounts.accounts[user_id] = replace(account, deletion_state=value)

    async def start(
        self, user_id: uuid.UUID, *, request_id: uuid.UUID, now: datetime, audit: AuditEntry
    ) -> tuple[DeletionRequest, bool] | None:
        async with self._lock:
            exists, state = self._state_of(user_id)
            if not exists or state == "completed":
                return None
            for request in self.requests.values():
                if request.user_id == user_id and request.is_open:
                    if state is None:
                        self._set_state(user_id, "pending")
                    return request, False
            await self._write(audit)
            request = DeletionRequest(request_id, user_id, "pending", now)
            self.requests[request_id] = request
            for step in DELETION_STEPS:
                self.steps[(request_id, step)] = StepState(request_id, step, updated_at=now)
            self._set_state(user_id, "pending")
            return request, True

    async def get_request(self, request_id: uuid.UUID) -> DeletionRequest | None:
        return self.requests.get(request_id)

    async def list_for_user(self, user_id: uuid.UUID) -> list[DeletionRequest]:
        """The user's deletion requests, newest first."""
        rows = [r for r in self.requests.values() if r.user_id == user_id]
        return sorted(rows, key=lambda r: r.requested_at, reverse=True)

    async def open_requests(self, limit: int) -> list[uuid.UUID]:
        rows = sorted((r for r in self.requests.values() if r.is_open), key=lambda r: r.requested_at)
        return [r.id for r in rows[: max(0, limit)]]

    async def list_steps(self, request_id: uuid.UUID) -> list[StepState]:
        return [self.steps[(request_id, s)] for s in DELETION_STEPS if (request_id, s) in self.steps]

    async def mark_in_progress(self, request_id: uuid.UUID, now: datetime) -> None:
        async with self._lock:
            request = self.requests.get(request_id)
            if request is not None and request.status == "pending":
                self.requests[request_id] = replace(request, status="in_progress")

    async def claim_step(
        self, request_id: uuid.UUID, step: str, *, now: datetime, lease: timedelta
    ) -> StepState | None:
        async with self._lock:
            state = self.steps.get((request_id, step))
            if state is None or not state.claimable(now, lease):
                return None
            claimed = replace(state, status="in_progress", updated_at=now)
            self.steps[(request_id, step)] = claimed
            return claimed

    async def save_step(self, state: StepState) -> None:
        async with self._lock:
            self.steps[(state.request_id, state.step)] = state

    async def complete(self, request: DeletionRequest, *, now: datetime, audit: AuditEntry) -> None:
        async with self._lock:
            await self._write(audit)
            current = self.requests.get(request.id, request)
            self.requests[request.id] = replace(current, status="completed", completed_at=now)
            self._set_state(request.user_id, "completed")

    async def audit(self, entry: AuditEntry) -> None:
        await self._write(entry)


class InMemoryAccountData:
    """:class:`AccountDataStore` in memory (tests, DB-less development).

    Seed the dicts directly. With ``accounts`` (and ``envelope`` for
    ``email_ct``) the address is read from and erased on the
    :class:`~ddi_ai.accounts.service.InMemoryAccountStore`; otherwise
    :attr:`emails` is used. :attr:`rows` holds a row count per table and user.
    """

    def __init__(self, *, accounts: InMemoryAccountStore | None = None, envelope: Envelope | None = None) -> None:
        self.accounts = accounts
        self.envelope = envelope
        self.subscriptions: dict[uuid.UUID, dict[str, str]] = {}  # user -> purchase ref -> subscription id
        self.cancelled: dict[uuid.UUID, list[str]] = {}  # user -> refs cancelled by the deletion
        self.voices: dict[uuid.UUID, list[ProviderVoice]] = {}
        self.media_refs: dict[uuid.UUID, MediaRefs] = {}
        self.rows: dict[uuid.UUID, dict[str, int]] = {}
        self.purchases: dict[uuid.UUID, list[FinancialRecord]] = {}
        self.pseudonymous: list[PseudonymousRecord] = []
        self.emails: dict[uuid.UUID, str] = {}
        self._lock = threading.Lock()

    async def subscription_ids(self, user_id: uuid.UUID) -> list[SubscriptionRef]:
        with self._lock:
            subs = self.subscriptions.get(user_id, {})
            return [SubscriptionRef(ref, sub) for ref, sub in sorted(subs.items())]

    async def mark_subscription_cancelled(self, user_id: uuid.UUID, ref: str) -> None:
        with self._lock:
            if self.subscriptions.get(user_id, {}).pop(ref, None) is not None:
                self.cancelled.setdefault(user_id, []).append(ref)

    async def provider_voices(self, user_id: uuid.UUID) -> list[ProviderVoice]:
        with self._lock:
            return list(self.voices.get(user_id, []))

    async def mark_provider_voice_deleted(self, user_id: uuid.UUID, profile_id: uuid.UUID) -> None:
        with self._lock:
            self.voices[user_id] = [v for v in self.voices.get(user_id, []) if v.profile_id != profile_id]

    async def media(self, user_id: uuid.UUID) -> MediaRefs:
        with self._lock:
            return self.media_refs.get(user_id, MediaRefs())

    async def delete_rows(self, user_id: uuid.UUID, *, keep_request_id: uuid.UUID) -> dict[str, int]:
        with self._lock:
            counts = self.rows.pop(user_id, {})
            # Media and voices go with their rows (the steps before already removed their contents).
            self.media_refs.pop(user_id, None)
            self.voices.pop(user_id, None)
            self.subscriptions.pop(user_id, None)
            if self.accounts is not None and user_id in self.accounts.accounts:
                account = self.accounts.accounts[user_id]
                self.accounts.accounts[user_id] = replace(account, password_hash=UNUSABLE_PASSWORD_HASH)
            return dict(counts)

    async def pseudonymise_financial(self, user_id: uuid.UUID, *, pseudonym_id: uuid.UUID, now: datetime) -> int:
        with self._lock:
            records = self.purchases.pop(user_id, [])
            for record in records:
                self.pseudonymous.append(
                    PseudonymousRecord(
                        id=uuid.uuid4(), pseudonym_id=pseudonym_id, plan_id=record.plan_id,
                        plan_type=record.plan_type, amount=record.amount, currency=record.currency,
                        status=record.status, occurred_at=record.created_at,
                        status_changed_at=record.updated_at, moved_at=now,
                    )
                )
            return len(records)

    async def email_address(self, user_id: uuid.UUID) -> str | None:
        if self.accounts is not None:
            account = self.accounts.accounts.get(user_id)
            if account is None:
                return None
            if account.email_ct is None or self.envelope is None:
                return None
            return self.envelope.decrypt_text(
                EMAIL_KEY_CATEGORY, account.email_ct, aad("users", "email_ct", account.id)
            )
        with self._lock:
            return self.emails.get(user_id)

    async def erase_email(self, user_id: uuid.UUID) -> None:
        with self._lock:
            self.emails.pop(user_id, None)
            if self.accounts is not None and user_id in self.accounts.accounts:
                account = self.accounts.accounts[user_id]
                self.accounts.accounts[user_id] = replace(account, email_ct=None, email_hmac="")


# =================================================================== SQL stores


def _maker_or_default(sessionmaker: Callable[[], Any] | None) -> Callable[[], Any]:
    if sessionmaker is not None:
        return sessionmaker
    from ddi_ai.db.session import get_async_sessionmaker

    return get_async_sessionmaker()


def _step_from_row(row: Any) -> StepState:
    m = row._mapping
    return StepState(
        request_id=m["request_id"],
        step=m["step"],
        status=m["status"],
        attempts=int(m["attempts"]),
        next_attempt_at=m["next_attempt_at"],
        last_error=m["last_error"],
        last_alert_at=m["last_alert_at"],
        completed_at=m["completed_at"],
        updated_at=m["updated_at"],
    )


def _request_from_row(row: Any) -> DeletionRequest:
    m = row._mapping
    return DeletionRequest(
        id=m["id"], user_id=m["user_id"], status=m["status"],
        requested_at=m["requested_at"], completed_at=m["completed_at"],
    )


class SqlDeletionStore:
    """:class:`DeletionStore` over ``privacy_requests``, ``deletion_steps`` and ``users`` (PostgreSQL).

    Audit entries are appended with :class:`~ddi_ai.security.audit.AuditLog` in
    the same transaction as the change they record.
    """

    def __init__(self, sessionmaker: Callable[[], Any] | None = None, *, audit_log: Any = None) -> None:
        self._sessionmaker = sessionmaker
        self._audit_log = audit_log

    def _maker(self) -> Callable[[], Any]:
        self._sessionmaker = _maker_or_default(self._sessionmaker)
        return self._sessionmaker

    def _log(self) -> Any:
        if self._audit_log is None:
            from ddi_ai.security.audit import AuditLog

            self._audit_log = AuditLog()
        return self._audit_log

    @staticmethod
    def _tables() -> tuple[Any, Any, Any]:
        from ddi_ai.db.tables import DeletionStep, PrivacyRequest, User

        return PrivacyRequest.__table__, DeletionStep.__table__, User.__table__

    async def start(
        self, user_id: uuid.UUID, *, request_id: uuid.UUID, now: datetime, audit: AuditEntry
    ) -> tuple[DeletionRequest, bool] | None:
        from sqlalchemy import insert, select, update

        requests, steps, users = self._tables()
        async with self._maker()() as session:
            user = (
                await session.execute(
                    select(users.c.id, users.c.deletion_state).where(users.c.id == user_id).with_for_update()
                )
            ).first()
            if user is None or user.deletion_state == "completed":
                await session.rollback()
                return None
            existing = (
                await session.execute(
                    select(requests).where(
                        requests.c.user_id == user_id,
                        requests.c.kind == "deletion",
                        requests.c.status.in_(REQUEST_OPEN_STATUSES),
                    )
                )
            ).first()
            if existing is not None:
                if user.deletion_state is None:
                    await session.execute(update(users).where(users.c.id == user_id).values(deletion_state="pending"))
                await session.commit()
                return _request_from_row(existing), False
            await session.execute(
                insert(requests).values(
                    id=request_id, user_id=user_id, kind="deletion", status="pending", requested_at=now, updated_at=now
                )
            )
            await session.execute(
                insert(steps),
                [
                    {"request_id": request_id, "step": step, "status": "pending", "attempts": 0, "updated_at": now}
                    for step in DELETION_STEPS
                ],
            )
            await session.execute(update(users).where(users.c.id == user_id).values(deletion_state="pending"))
            await self._log().append(session, audit)  # raises -> rolled back on exit
            await session.commit()
        return DeletionRequest(request_id, user_id, "pending", now), True

    async def get_request(self, request_id: uuid.UUID) -> DeletionRequest | None:
        from sqlalchemy import select

        requests, _, _ = self._tables()
        async with self._maker()() as session:
            row = (
                await session.execute(
                    select(requests).where(requests.c.id == request_id, requests.c.kind == "deletion")
                )
            ).first()
        return None if row is None else _request_from_row(row)

    async def list_for_user(self, user_id: uuid.UUID) -> list[DeletionRequest]:
        """The user's deletion requests, newest first."""
        from sqlalchemy import select

        requests, _, _ = self._tables()
        async with self._maker()() as session:
            rows = (
                await session.execute(
                    select(requests)
                    .where(requests.c.user_id == user_id, requests.c.kind == "deletion")
                    .order_by(requests.c.requested_at.desc())
                )
            ).all()
        return [_request_from_row(r) for r in rows]

    async def open_requests(self, limit: int) -> list[uuid.UUID]:
        from sqlalchemy import select

        requests, _, _ = self._tables()
        async with self._maker()() as session:
            rows = (
                await session.execute(
                    select(requests.c.id)
                    .where(requests.c.kind == "deletion", requests.c.status.in_(REQUEST_OPEN_STATUSES))
                    .order_by(requests.c.requested_at)
                    .limit(max(0, limit))
                )
            ).all()
        return [r[0] for r in rows]

    async def list_steps(self, request_id: uuid.UUID) -> list[StepState]:
        from sqlalchemy import select

        _, steps, _ = self._tables()
        async with self._maker()() as session:
            rows = (await session.execute(select(steps).where(steps.c.request_id == request_id))).all()
        by_step = {r._mapping["step"]: _step_from_row(r) for r in rows}
        return [by_step[s] for s in DELETION_STEPS if s in by_step]

    async def mark_in_progress(self, request_id: uuid.UUID, now: datetime) -> None:
        from sqlalchemy import update

        requests, _, _ = self._tables()
        async with self._maker()() as session:
            await session.execute(
                update(requests)
                .where(requests.c.id == request_id, requests.c.status == "pending")
                .values(status="in_progress", updated_at=now)
            )
            await session.commit()

    async def claim_step(
        self, request_id: uuid.UUID, step: str, *, now: datetime, lease: timedelta
    ) -> StepState | None:
        from sqlalchemy import and_, not_, or_, update

        _, steps, _ = self._tables()
        claimable = and_(
            steps.c.request_id == request_id,
            steps.c.step == step,
            not_(and_(steps.c.step == STEP_CONFIRM_EMAIL, steps.c.attempts >= CONFIRM_EMAIL_MAX_ATTEMPTS)),
            or_(
                and_(
                    steps.c.status.in_(("pending", "failed")),
                    or_(steps.c.next_attempt_at.is_(None), steps.c.next_attempt_at <= now),
                ),
                and_(steps.c.status == "in_progress", steps.c.updated_at <= now - lease),
            ),
        )
        async with self._maker()() as session:
            row = (
                await session.execute(
                    update(steps).where(claimable).values(status="in_progress", updated_at=now).returning(*steps.c)
                )
            ).first()
            await session.commit()
        return None if row is None else _step_from_row(row)

    async def save_step(self, state: StepState) -> None:
        from sqlalchemy import update

        _, steps, _ = self._tables()
        async with self._maker()() as session:
            await session.execute(
                update(steps)
                .where(steps.c.request_id == state.request_id, steps.c.step == state.step)
                .values(
                    status=state.status,
                    attempts=state.attempts,
                    next_attempt_at=state.next_attempt_at,
                    last_error=state.last_error,
                    last_alert_at=state.last_alert_at,
                    completed_at=state.completed_at,
                    updated_at=state.updated_at or _utc_now(),
                )
            )
            await session.commit()

    async def complete(self, request: DeletionRequest, *, now: datetime, audit: AuditEntry) -> None:
        from sqlalchemy import update

        requests, _, users = self._tables()
        async with self._maker()() as session:
            await session.execute(
                update(requests)
                .where(requests.c.id == request.id)
                .values(status="completed", completed_at=now, updated_at=now)
            )
            await session.execute(
                update(users).where(users.c.id == request.user_id).values(deletion_state="completed")
            )
            await self._log().append(session, audit)
            await session.commit()

    async def audit(self, entry: AuditEntry) -> None:
        async with self._maker()() as session:
            await self._log().append(session, entry)
            await session.commit()


class SqlAccountData:
    """:class:`AccountDataStore` over the PostgreSQL tables (see the module docstring for what goes).

    ``envelope`` needs the ``payment`` (subscription ids) and ``email`` (address) data keys.
    """

    def __init__(self, envelope: Envelope, sessionmaker: Callable[[], Any] | None = None) -> None:
        self.envelope = envelope
        self._sessionmaker = sessionmaker

    def __repr__(self) -> str:
        return "SqlAccountData()"

    def _maker(self) -> Callable[[], Any]:
        self._sessionmaker = _maker_or_default(self._sessionmaker)
        return self._sessionmaker

    async def subscription_ids(self, user_id: uuid.UUID) -> list[SubscriptionRef]:
        from sqlalchemy import select

        from ddi_ai.db.tables import Purchase, Subscription

        p, s = Purchase.__table__, Subscription.__table__
        async with self._maker()() as session:
            rows = (
                await session.execute(
                    select(p.c.id, p.c.subscription_ct, s.c.status)
                    .select_from(p.outerjoin(s, s.c.id == p.c.id))  # subscriptions.id is the purchase id
                    .where(p.c.user_id == user_id, p.c.subscription_ct.is_not(None))
                    .order_by(p.c.created_at)
                )
            ).all()
        out: list[SubscriptionRef] = []
        seen: set[str] = set()
        for purchase_id, ciphertext, status in rows:
            if status in SUBSCRIPTION_ENDED_STATUSES:
                continue
            sub_id = self.envelope.decrypt_text(
                PAYMENT_KEY_CATEGORY, bytes(ciphertext), aad("purchases", "subscription_ct", purchase_id)
            )
            if sub_id and sub_id not in seen:
                seen.add(sub_id)
                out.append(SubscriptionRef(str(purchase_id), sub_id))
        return out

    async def mark_subscription_cancelled(self, user_id: uuid.UUID, ref: str) -> None:
        from sqlalchemy import update

        from ddi_ai.db.tables import Purchase, Subscription

        p, s = Purchase.__table__, Subscription.__table__
        purchase_id = _as_uuid(ref, "ref")
        async with self._maker()() as session:
            await session.execute(
                update(s)
                .where(s.c.id == purchase_id, s.c.user_id == user_id)
                .values(status="canceled", cancel_at_period_end=False)
            )
            await session.execute(
                update(p).where(p.c.id == purchase_id, p.c.user_id == user_id).values(subscription_ct=None)
            )
            await session.commit()

    async def provider_voices(self, user_id: uuid.UUID) -> list[ProviderVoice]:
        from sqlalchemy import select

        from ddi_ai.db.tables import VoiceProfile

        v = VoiceProfile.__table__
        async with self._maker()() as session:
            rows = (
                await session.execute(
                    select(v.c.id, v.c.provider, v.c.provider_voice_id)
                    .where(v.c.owner_id == str(user_id), v.c.provider_voice_id.is_not(None))
                    .order_by(v.c.created_at)
                )
            ).all()
        return [ProviderVoice(r[0], r[1], r[2]) for r in rows if r[2] and str(r[2]).strip()]

    async def mark_provider_voice_deleted(self, user_id: uuid.UUID, profile_id: uuid.UUID) -> None:
        from sqlalchemy import update

        from ddi_ai.db.tables import VoiceProfile

        v = VoiceProfile.__table__
        async with self._maker()() as session:
            await session.execute(
                update(v).where(v.c.id == profile_id, v.c.owner_id == str(user_id)).values(provider_voice_id=None)
            )
            await session.commit()

    async def media(self, user_id: uuid.UUID) -> MediaRefs:
        from sqlalchemy import select

        from ddi_ai.db.tables import BrandAsset, CourseListing, PrivacyRequest, VoiceProfile
        from ddi_ai.storage.voice_stores import profile_audio_prefix

        v, r, c = VoiceProfile.__table__, PrivacyRequest.__table__, CourseListing.__table__
        a = BrandAsset.__table__
        async with self._maker()() as session:
            profiles = (await session.execute(select(v.c.id).where(v.c.owner_id == str(user_id)))).all()
            exports = (
                await session.execute(
                    select(r.c.file_key).where(
                        r.c.user_id == user_id, r.c.kind == "export", r.c.file_key.is_not(None)
                    )
                )
            ).all()
            courses = (
                await session.execute(
                    select(c.c.slug).where(c.c.owner_user_id == user_id, c.c.kind == "custom")
                )
            ).all()
            brand_files = (
                await session.execute(
                    select(a.c.storage_key).where(a.c.owner_kind == "user", a.c.owner_user_id == user_id)
                )
            ).all()
        return MediaRefs(
            voice_prefixes=tuple(profile_audio_prefix(row[0]) for row in profiles),
            file_prefixes=tuple(f"courses/{row[0]}" for row in courses if row[0]),
            file_keys=tuple(row[0] for row in exports if row[0])
            + tuple(row[0] for row in brand_files if is_brand_asset_key(row[0])),
        )

    async def delete_rows(self, user_id: uuid.UUID, *, keep_request_id: uuid.UUID) -> dict[str, int]:
        from sqlalchemy import delete, select, text, update

        from ddi_ai.db import tables as t

        uid_text = str(user_id)
        counts: dict[str, int] = {}

        async def run(session: Any, name: str, stmt: Any) -> None:
            result = await session.execute(stmt)
            counts[name] = counts.get(name, 0) + int(result.rowcount or 0)

        async with self._maker()() as session:
            await session.execute(text(f"SET LOCAL {t.LEDGER_ERASE_SETTING} = 'on'"))
            listings = t.CourseListing.__table__
            slugs = [
                row[0]
                for row in (
                    await session.execute(
                        select(listings.c.slug).where(listings.c.owner_user_id == user_id, listings.c.kind == "custom")
                    )
                ).all()
            ]
            by_user = (
                ("assistant_conversations", t.AssistantConversation.__table__),
                ("support_requests", t.SupportRequest.__table__),
                ("auth_sessions", t.AuthSession.__table__),
                ("auth_tokens", t.AuthToken.__table__),
                ("mfa_recovery_codes", t.MfaRecoveryCode.__table__),
                ("legal_acceptances", t.LegalAcceptance.__table__),
                ("user_preferences", t.UserPreference.__table__),
                ("entitlements", t.Entitlement.__table__),
                ("program_runs_billing", t.ProgramRunBilling.__table__),
                ("credit_ledger", t.CreditLedgerEntry.__table__),
                ("credit_accounts", t.CreditAccount.__table__),
                ("subscriptions", t.Subscription.__table__),
            )
            for name, table in by_user:
                await run(session, name, delete(table).where(table.c.user_id == user_id))
            # Learning records and branding (migration 0012; Req 15.9, 17.8, 24.12). The user's
            # Brand_Asset files were removed by delete_media; Org assets the user uploaded and
            # Org_Branding the user last changed stay, without the user's id.
            for name, table in (
                ("user_branding_override", t.UserBrandingOverride.__table__),
                ("lesson_completions", t.LessonCompletion.__table__),
                ("learning_events", t.LearningEvent.__table__),
                ("saved_courses", t.SavedCourse.__table__),
                ("learner_goals", t.LearnerGoal.__table__),
                ("course_completions", t.CourseCompletion.__table__),
                # Practice exam runs (migration 0013): no answers are stored, only ids, timings and scores.
                ("practice_exam_runs", t.PracticeExamRun.__table__),
            ):
                await run(session, name, delete(table).where(table.c.user_id == user_id))
            brand_assets = t.BrandAsset.__table__
            await run(
                session,
                "brand_assets",
                delete(brand_assets).where(
                    brand_assets.c.owner_kind == "user", brand_assets.c.owner_user_id == user_id
                ),
            )
            await session.execute(
                update(brand_assets).where(brand_assets.c.uploaded_by == user_id).values(uploaded_by=None)
            )
            org_branding = t.OrgBranding.__table__
            await session.execute(
                update(org_branding).where(org_branding.c.updated_by == user_id).values(updated_by=None)
            )
            usage = t.CostUsage.__table__
            await run(
                session, "cost_usage",
                delete(usage).where(usage.c.scope.in_(("gen_user", "asst_user")), usage.c.scope_id == uid_text),
            )
            if slugs:
                courses = t.Course.__table__
                await run(session, "courses", delete(courses).where(courses.c.slug.in_(slugs)))
            await run(session, "course_listings", delete(listings).where(listings.c.owner_user_id == user_id))
            voices = t.VoiceProfile.__table__
            await run(session, "voice_profiles", delete(voices).where(voices.c.owner_id == uid_text))
            requests = t.PrivacyRequest.__table__
            await run(
                session, "privacy_requests",
                delete(requests).where(requests.c.user_id == user_id, requests.c.id != keep_request_id),
            )
            users = t.User.__table__
            await session.execute(
                update(users)
                .where(users.c.id == user_id)
                .values(
                    display_name_ct=None,
                    mfa_secret_ct=None,
                    mfa_enabled=False,
                    mfa_last_step=None,
                    stripe_customer_ct=None,
                    password_hash=UNUSABLE_PASSWORD_HASH,
                )
            )
            await session.commit()
        return counts

    async def pseudonymise_financial(self, user_id: uuid.UUID, *, pseudonym_id: uuid.UUID, now: datetime) -> int:
        from sqlalchemy import delete, insert, select

        from ddi_ai.db.tables import Purchase, PseudonymFinancialRecord

        p, f = Purchase.__table__, PseudonymFinancialRecord.__table__
        async with self._maker()() as session:
            rows = (
                await session.execute(
                    select(
                        p.c.id, p.c.plan_id, p.c.plan_type, p.c.amount, p.c.currency, p.c.status,
                        p.c.created_at, p.c.updated_at,
                    )
                    .where(p.c.user_id == user_id)
                    .with_for_update()
                )
            ).all()
            if rows:
                await session.execute(
                    insert(f),
                    [
                        {
                            "id": uuid.uuid4(),
                            "pseudonym_id": pseudonym_id,
                            "plan_id": r.plan_id,
                            "plan_type": r.plan_type,
                            "amount": r.amount,
                            "currency": r.currency,
                            "status": r.status,
                            "occurred_at": r.created_at,
                            "status_changed_at": r.updated_at,
                            "moved_at": now,
                        }
                        for r in rows
                    ],
                )
                await session.execute(delete(p).where(p.c.id.in_([r.id for r in rows])))
            await session.commit()
        return len(rows)

    async def email_address(self, user_id: uuid.UUID) -> str | None:
        from sqlalchemy import select

        from ddi_ai.db.tables import User

        users = User.__table__
        async with self._maker()() as session:
            row = (
                await session.execute(select(users.c.email_ct).where(users.c.id == user_id))
            ).first()
        if row is None or row[0] is None:
            return None
        return self.envelope.decrypt_text(EMAIL_KEY_CATEGORY, bytes(row[0]), aad("users", "email_ct", user_id))

    async def erase_email(self, user_id: uuid.UUID) -> None:
        from sqlalchemy import update

        from ddi_ai.db.tables import User

        users = User.__table__
        async with self._maker()() as session:
            await session.execute(
                update(users)
                .where(users.c.id == user_id)
                .values(email_ct=None, email_hmac=None)
            )
            await session.commit()
