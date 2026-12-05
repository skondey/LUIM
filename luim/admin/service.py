"""Admin_Console service (task 11.1; design "Admin_Console").

:class:`AdminService` implements the Admin actions behind ``api/routers/admin.py``.

Role change and deactivation (Req 12.4, 12.5, 13.4, 13.7)
    Delegated to :class:`luim.accounts.service.AuthService`, which validates
    the role and reason, runs the last-Admin guard inside the transaction (the
    SQL store locks every active Admin row ``FOR UPDATE`` before the target),
    refuses self-deactivation, writes the audit entry in the same transaction
    and then raises the Security_Event that revokes the target's Sessions.

Entitlements and Credits (Req 13.1, 13.2, 13.5)
    Grant (source ``admin_grant``, one scope, validity window), revocation and
    Credit adjustment (signed whole number, non-zero, -100,000..+100,000). Each
    needs a reason of 10 to 500 characters. All fields are checked first and
    every invalid field is reported in one :class:`AdminValidationError`. The
    change, the target-user lock (``FOR SHARE``) and the success entry run in
    one :class:`AdminTransaction`: if the entry cannot be written, the change
    is rolled back, Admins are alerted and the Admin gets ``not_recorded``
    (Req 20.8).

Users (Req 13.3)
    Search is exact-match only: the query is trimmed and casefolded, then
    looked up by its HMAC blind index, so it returns 0 or 1 users and partial
    matches return nothing. Results carry the masked address (first character
    of the local part plus the full domain). Reveal decrypts the address and
    returns it only after the reveal entry is written.

Billing review (Req 9.10)
    Lists the webhook events that matched no user, Plan or purchase.

Caps (Req 28.7, 28.12)
    Cap values come from config (:meth:`CapLimits.from_config`). An Admin
    change is stored in ``cap_changes``; the newest row per cap overrides the
    config value. :class:`CapLimitsCache` combines both and is the ``limits``
    callable passed to :class:`luim.billing.caps.CapService`, so a change
    applies to the next check in this process. Other processes pick it up on
    :meth:`CapLimitsCache.refresh`. Each change records the Admin id, cap name,
    cap scope, previous and new value, reason and UTC time in ``cap_changes``
    and the Audit_Log, in one transaction.

Every action, accepted or refused, writes an ``admin.*`` (or ``auth.*`` for
role changes and deactivations) entry. Entries carry user ids, never
addresses.

Stores: :class:`SqlAdminStore` (PostgreSQL) and :class:`InMemoryAdminStore`
(tests; Entitlement, ledger and audit state is snapshotted and restored on
rollback, like :class:`luim.billing.webhooks.InMemoryWebhookStore`).
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypeVar, runtime_checkable

from luim.access.model import Scope
from luim.accounts import password_policy
from luim.accounts.service import (
    ACTION_DEACTIVATE,
    ACTION_ROLE_CHANGE,
    MAX_EMAIL_LENGTH,
    REASON_MAX_LENGTH,
    REASON_MIN_LENGTH,
    ROLE_ADMIN,
    Account,
    AccountStore,
    AdminActionRejected,
    AdminChangeResult,
    FieldProblem,
    account_email,
)
from luim.billing.caps import CAP_CONFIG_KEYS, CAP_KINDS, AlertSink, CapLimits, CapValueError, parse_usd
from luim.billing.entitlements import (
    SCOPE_REF_MAX,
    EntitlementChange,
    EntitlementNotFound,
    EntitlementRecord,
    EntitlementValueError,
    InMemoryEntitlementStore,
)
from luim.billing.ledger import ADJUST_MAX, ADJUST_MIN, InMemoryCreditLedger, LedgerChange, LedgerValueError
from luim.security.audit import AuditEntry, AuditEntryError, AuditError, AuditWriteError, InMemoryAuditStore
from luim.security.crypto import Envelope, blind_index, normalise_email

if TYPE_CHECKING:  # pragma: no cover
    from luim.billing.entitlements import EntitlementStore
    from luim.billing.ledger import CreditLedger
    from luim.billing.webhooks import InMemoryWebhookStore
    from luim.security.audit import AuditLog

__all__ = [
    "ACTION_BILLING_REVIEW",
    "ACTION_CAP_CHANGE",
    "ACTION_CREDIT_ADJUST",
    "ACTION_EMAIL_REVEAL",
    "ACTION_ENTITLEMENT_GRANT",
    "ACTION_ENTITLEMENT_REVOKE",
    "ACTION_USER_SEARCH",
    "CAP_SCOPE_NAMES",
    "CAP_VALUE_MAX",
    "AccountAdminActions",
    "AdminService",
    "AdminStore",
    "AdminTransaction",
    "AdminUserView",
    "AdminValidationError",
    "BillingReviewEntry",
    "CapChangeRecord",
    "CapLimitsCache",
    "InMemoryAdminStore",
    "SqlAdminStore",
    "effective_limits",
    "mask_address",
]

logger = logging.getLogger(__name__)

ACTION_ENTITLEMENT_GRANT = "admin.entitlement_grant"
ACTION_ENTITLEMENT_REVOKE = "admin.entitlement_revoke"
ACTION_CREDIT_ADJUST = "admin.credit_adjust"
ACTION_USER_SEARCH = "admin.user_search"
ACTION_USER_CREATE = "admin.user_create"
ACTION_EMAIL_REVEAL = "admin.email_reveal"
ACTION_BILLING_REVIEW = "admin.billing_review_list"
ACTION_CAP_CHANGE = "admin.cap_change"

# cap_changes.cap_scope per cap kind (luim.db.tables.CAP_SCOPES).
CAP_SCOPE_NAMES: Mapping[str, str] = {
    "gen_user": "per_user",
    "gen_platform": "platform",
    "asst_user": "per_user",
    "asst_ip": "per_ip",
    "asst_platform": "platform",
}
_CAP_KIND_BY_NAME: Mapping[str, str] = {name: kind for kind, name in CAP_CONFIG_KEYS.items()}
CAP_VALUE_MAX = Decimal("100000")  # cap_changes.new_usd range 0.00..100000.00
_CENT = Decimal("0.01")
REVIEW_LIMIT_MAX = 500
EMAIL_CATEGORY = "email"
EMAIL_MASK = "***"
ALERT_AUDIT_WRITE_FAILED = "audit_write_failed"

REASON_MESSAGE = f"Give a reason of {REASON_MIN_LENGTH} to {REASON_MAX_LENGTH} characters."
USER_NOT_FOUND = "User not found."
NOT_RECORDED_MESSAGE = "The change was not saved because it could not be recorded. Try again."
_EMAIL_IN_TEXT = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")  # same rule as the Audit_Log

Clock = Callable[[], datetime]
T = TypeVar("T")


def _utc_now() -> datetime:
    return datetime.now(UTC)


# =================================================================== errors and values


class AdminValidationError(AdminActionRejected):
    """The submission has invalid fields (Req 13.5); one problem per field, nothing changed."""

    def __init__(self, problems: Sequence[FieldProblem]) -> None:
        super().__init__("The form has errors.", code="validation_failed", status=422)
        self.problems = tuple(problems)

    @property
    def fields(self) -> tuple[str, ...]:
        return tuple(p.field for p in self.problems)


class _Refused(Exception):
    """Raised inside a transaction to roll it back and refuse the action."""

    def __init__(self, code: str, message: str, status: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class AdminUserView:
    """One user in Admin_Console lists and search results (address masked, Req 13.3)."""

    id: uuid.UUID
    masked_email: str | None
    role: str | None
    is_active: bool
    email_verified: bool
    deletion_state: str | None


@dataclass(frozen=True)
class BillingReviewEntry:
    """One ``billing_review`` item with its event type (Req 9.10)."""

    event_id: str
    event_type: str | None
    unmatched_ref: str
    created_at: datetime
    resolved_at: datetime | None = None


@dataclass(frozen=True)
class CapChangeRecord:
    """One ``cap_changes`` row (Req 28.12). ``previous_usd`` is None when the cap had no value."""

    id: uuid.UUID
    actor_id: str
    kind: str
    cap_name: str
    cap_scope: str
    previous_usd: Decimal | None
    new_usd: Decimal
    reason: str
    changed_at: datetime


def mask_address(email: str | None) -> str | None:
    """``alice@example.com`` -> ``a***@example.com``; anything without a local part and domain -> ``***``."""
    if email is None:
        return None
    local, sep, domain = email.rpartition("@")
    if not sep or not local or not domain:
        return EMAIL_MASK
    return f"{local[0]}{EMAIL_MASK}@{domain}"


# =================================================================== caps


def _cap_kind(cap: object) -> str | None:
    """Cap kind from a kind (``gen_user``) or its config key (``billing.monthly_caps_usd.per_user``)."""
    if cap in CAP_KINDS:
        return str(cap)
    return _CAP_KIND_BY_NAME.get(cap) if isinstance(cap, str) else None


def effective_limits(base: CapLimits, overrides: Mapping[str, Decimal]) -> CapLimits:
    """``base`` with each overridden cap kind replaced by its Admin value."""
    known = {kind: value for kind, value in overrides.items() if kind in CAP_KINDS}
    return replace(base, **known) if known else base


class CapLimitsCache:
    """Config caps plus Admin overrides; call it to get the current :class:`CapLimits`.

    Pass an instance as ``CapService(limits=...)``. ``base`` is a value or a
    zero-argument callable (for config reloads).
    """

    def __init__(
        self, base: CapLimits | Callable[[], CapLimits], overrides: Mapping[str, Decimal] | None = None
    ) -> None:
        self._base = base
        self._overrides: dict[str, Decimal] = dict(overrides or {})

    def base(self) -> CapLimits:
        return self._base() if callable(self._base) else self._base

    def overrides(self) -> dict[str, Decimal]:
        return dict(self._overrides)

    def __call__(self) -> CapLimits:
        return effective_limits(self.base(), self._overrides)

    def set_override(self, kind: str, value: Decimal) -> None:
        if kind not in CAP_KINDS:
            raise CapValueError(f"unknown cap kind {kind!r}")
        self._overrides = {**self._overrides, kind: value}

    async def refresh(self, store: AdminStore) -> CapLimits:
        """Reload the overrides from ``store`` (changes made by other processes)."""
        self._overrides = dict(await store.cap_overrides())
        return self()


# =================================================================== store protocols


class AdminTransaction(Protocol):
    """Everything an Admin change writes, inside one transaction (commit or roll back together)."""

    async def lock_user(self, user_id: uuid.UUID) -> bool:
        """Lock the user row against deletion for the transaction; False if it does not exist."""
        ...

    async def grant_entitlement(
        self, user_id: uuid.UUID, scope: Scope, *, valid_from: datetime, valid_until: datetime | None
    ) -> EntitlementChange: ...

    async def revoke_entitlement(self, user_id: uuid.UUID, entitlement_id: uuid.UUID) -> EntitlementChange: ...

    async def adjust_credits(self, user_id: uuid.UUID, amount: int, *, actor_id: str, reason: str) -> LedgerChange: ...

    async def current_cap(self, kind: str) -> Decimal | None:
        """The newest Admin value of the cap (locked until the transaction ends), or None."""
        ...

    async def record_cap_change(self, change: CapChangeRecord) -> None: ...

    async def audit(self, entry: AuditEntry) -> None: ...


class AdminStore(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[AdminTransaction]: ...

    async def audit(self, entry: AuditEntry) -> None:
        """Append one entry in its own transaction (refusals, reads)."""
        ...

    async def billing_review(self, *, include_resolved: bool, limit: int) -> list[BillingReviewEntry]: ...

    async def cap_overrides(self) -> dict[str, Decimal]:
        """Newest Admin value per cap kind."""
        ...


@runtime_checkable
class AccountAdminActions(Protocol):
    """Account-management actions implemented by :class:`luim.accounts.service.AuthService`."""

    async def create_user_by_admin(
        self,
        admin: object,
        email: object,
        password: object,
        role: object,
        reason: object,
        ip: str | None = None,
    ) -> uuid.UUID: ...

    async def change_role(
        self, admin: object, user_id: object, role: object, reason: object = None, ip: str | None = None
    ) -> AdminChangeResult: ...

    async def deactivate(
        self, admin: object, user_id: object, reason: object, ip: str | None = None
    ) -> AdminChangeResult: ...


# =================================================================== validation helpers


def _as_uuid(value: object) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    candidate = getattr(value, "user_id", value)  # accepts an Access_Gate Subject
    try:
        return uuid.UUID(str(candidate))
    except (ValueError, TypeError):
        return None


def _safe_ip(ip: object) -> str | None:
    if ip is None:
        return None
    try:
        return str(ipaddress.ip_address(str(ip).strip()))
    except ValueError:
        return None


def _aware(value: object) -> bool:
    return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None


def _reason_problems(reason: object) -> list[FieldProblem]:
    if not isinstance(reason, str) or not REASON_MIN_LENGTH <= len(reason.strip()) <= REASON_MAX_LENGTH:
        return [FieldProblem("reason", "reason_invalid", REASON_MESSAGE)]
    if _EMAIL_IN_TEXT.search(reason):
        return [FieldProblem("reason", "reason_contains_email", "The reason must not contain an email address.")]
    return []


def _amount_problems(amount: object) -> list[FieldProblem]:
    if isinstance(amount, bool) or not isinstance(amount, int):
        message = "The Credit amount must be a whole number."
    elif amount == 0:
        message = "The Credit amount must not be zero."
    elif not ADJUST_MIN <= amount <= ADJUST_MAX:
        message = f"The Credit amount must be between {ADJUST_MIN:,} and +{ADJUST_MAX:,}."
    else:
        return []
    return [FieldProblem("amount", "amount_invalid", message)]


def _scope_problems(scope: object) -> list[FieldProblem]:
    if not isinstance(scope, Scope):
        return [FieldProblem("scope", "scope_invalid", "Choose one course, all catalogue courses or Program_Builder.")]
    if scope.ref is not None and len(scope.ref) > SCOPE_REF_MAX:
        return [FieldProblem("scope", "scope_invalid", f"The course reference must be at most {SCOPE_REF_MAX} characters.")]
    return []


def _window(
    valid_from: object | None, valid_until: object | None, now: datetime
) -> tuple[datetime, datetime | None, list[FieldProblem]]:
    """Validity window (start defaults to now; optional end later than start and now, Req 13.1)."""
    problems: list[FieldProblem] = []
    start = now
    if valid_from is not None:
        if _aware(valid_from):
            start = valid_from.astimezone(UTC)  # type: ignore[union-attr]
        else:
            problems.append(FieldProblem("valid_from", "window_invalid", "The start must be a date and time in UTC."))
    end: datetime | None = None
    if valid_until is not None:
        if not _aware(valid_until):
            problems.append(FieldProblem("valid_until", "window_invalid", "The end must be a date and time in UTC."))
        else:
            end = valid_until.astimezone(UTC)  # type: ignore[union-attr]
            if end <= start or end <= now:
                problems.append(
                    FieldProblem("valid_until", "window_invalid", "The end must be later than the start and the current time.")
                )
    return start, end, problems


def _cap_value(value: object) -> tuple[Decimal | None, list[FieldProblem]]:
    message = f"The cap must be an amount in USD from 0.00 to {CAP_VALUE_MAX:,} with at most 2 decimal places."
    try:
        amount = parse_usd(value, "value")
    except CapValueError:
        return None, [FieldProblem("value", "cap_value_invalid", message)]
    if amount > CAP_VALUE_MAX or amount != amount.quantize(_CENT):
        return None, [FieldProblem("value", "cap_value_invalid", message)]
    return amount.quantize(_CENT), []


def _usd(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


# =================================================================== service


class AdminService:
    """Admin_Console actions (see module docstring).

    ``auth`` performs role changes and deactivations (an ``AuthService``).
    ``accounts`` is the same :class:`AccountStore` the ``AuthService`` uses;
    it reads the acting Admin, the target user and search matches.
    ``index_key`` defaults to ``LUIM_INDEX_KEY``. ``alerts`` receives the Admin
    alert when an audit entry cannot be written (Req 20.8).
    """

    def __init__(
        self,
        store: AdminStore,
        *,
        auth: AccountAdminActions,
        accounts: AccountStore,
        envelope: Envelope,
        caps: CapLimitsCache,
        index_key: object | None = None,
        alerts: AlertSink | None = None,
        clock: Clock = _utc_now,
    ) -> None:
        self.store = store
        self.auth = auth
        self.accounts = accounts
        self.envelope = envelope
        self.caps = caps
        self.index_key = index_key
        self.alerts = alerts
        self._clock = clock

    # ---------------------------------------------------------------- helpers

    def _now(self) -> datetime:
        now = self._clock()
        if not _aware(now):
            raise ValueError("clock must return a timezone-aware datetime")
        return now.astimezone(UTC)

    def _entry(
        self, action: str, outcome: Literal["success", "failure"], admin_id: object | None,
        target: object | None, ip: object | None, details: Mapping[str, Any], now: datetime | None = None,
    ) -> AuditEntry:
        return AuditEntry(
            action=action,
            outcome=outcome,
            actor_id=None if admin_id is None else str(admin_id),
            target_id=None if target is None else str(target),
            source_ip=_safe_ip(ip),
            details=dict(details),
            ts=now or self._now(),
        )

    async def _audit(
        self, action: str, outcome: Literal["success", "failure"], admin_id: object | None,
        target: object | None, ip: object | None, **details: Any,
    ) -> None:
        await self.store.audit(self._entry(action, outcome, admin_id, target, ip, details))

    async def _record_read(self, action: str, admin_id: uuid.UUID, target: object | None, ip: object | None, **details: Any) -> None:
        """Audit a read before its data is returned; no data leaves without an entry."""
        try:
            await self._audit(action, "success", admin_id, target, ip, **details)
        except AuditError:
            raise await self._not_recorded(action, admin_id, target) from None

    async def _require_admin(self, admin: object, action: str, target: object | None, ip: object | None) -> uuid.UUID:
        """The acting user must be an active Admin (server-side role, Req 13.6)."""
        admin_id = _as_uuid(admin)
        account = await self.accounts.get(admin_id) if admin_id is not None else None
        if account is None or account.role != ROLE_ADMIN or not account.can_sign_in:
            await self._audit(action, "failure", admin_id, target, ip, reason="forbidden")
            raise AdminActionRejected("Only an Admin can do this.", code="forbidden", status=403)
        return account.id

    async def _target(self, user_id: uuid.UUID | None) -> Account | None:
        if user_id is None:
            return None
        account = await self.accounts.get(user_id)
        return None if account is None or account.deletion_state == "completed" else account

    async def _target_problems(self, user_id: uuid.UUID | None) -> list[FieldProblem]:
        if await self._target(user_id) is None:
            return [FieldProblem("user_id", "not_found", USER_NOT_FOUND)]
        return []

    async def _invalid(
        self, action: str, admin_id: uuid.UUID, target: object | None, ip: object | None,
        problems: Sequence[FieldProblem],
    ) -> AdminValidationError:
        await self._audit(
            action, "failure", admin_id, target, ip,
            reason="validation_failed", fields=[{"field": p.field, "code": p.code} for p in problems],
        )
        return AdminValidationError(problems)

    async def _refuse(
        self, action: str, admin_id: uuid.UUID, target: object | None, ip: object | None,
        code: str, message: str, status: int,
    ) -> AdminActionRejected:
        await self._audit(action, "failure", admin_id, target, ip, reason=code)
        return AdminActionRejected(message, code=code, status=status)

    async def _not_recorded(self, action: str, admin: object | None, target: object | None) -> AdminActionRejected:
        """Alert Admins that an action was refused because its entry could not be written (Req 20.8)."""
        logger.error("admin action %s refused: audit entry could not be written", action)
        if self.alerts is not None:
            actor_id = None if admin is None else str(admin)
            target_id = None if target is None else str(target)
            payload = {"action": action, "actor_id": actor_id, "target_id": target_id, "at": self._now().isoformat()}
            out_of_band = getattr(self.alerts, "audit_write_failed", None)
            try:
                if callable(out_of_band):  # AlertDispatcher: the Audit_Log is unreliable, go out of band
                    await out_of_band(action, actor_id=actor_id, target_id=target_id, error="AuditWriteError")
                else:
                    await self.alerts.send_alert(ALERT_AUDIT_WRITE_FAILED, payload)
            except Exception:  # noqa: BLE001 - the refusal must still be returned
                logger.exception("audit-failure alert for %s could not be sent", action)
        return AdminActionRejected(NOT_RECORDED_MESSAGE, code="not_recorded", status=503)

    async def _commit(
        self,
        action: str,
        admin_id: uuid.UUID,
        target: object | None,
        ip: object | None,
        work: Callable[[AdminTransaction], Awaitable[tuple[T, Mapping[str, Any]]]],
    ) -> T:
        """Run ``work`` and its success entry in one transaction; any failure rolls both back."""
        now = self._now()
        try:
            async with self.store.transaction() as tx:
                result, details = await work(tx)
                await tx.audit(self._entry(action, "success", admin_id, target, ip, details, now))
        except _Refused as refused:
            raise await self._refuse(
                action, admin_id, target, ip, refused.code, refused.message, refused.status
            ) from None
        except (EntitlementValueError, LedgerValueError) as exc:
            raise await self._invalid(
                action, admin_id, target, ip, [FieldProblem("request", "invalid", str(exc))]
            ) from None
        except AuditEntryError:
            raise await self._invalid(
                action, admin_id, target, ip,
                [FieldProblem("reason", "reason_contains_email", "The reason must not contain an email address.")],
            ) from None
        except AuditError:
            raise await self._not_recorded(action, admin_id, target) from None
        return result

    # ---------------------------------------------------------------- roles and deactivation

    async def change_role(
        self, admin: object, user_id: object, role: object, reason: object, ip: str | None = None
    ) -> AdminChangeResult:
        """Role change (Req 12.4, 12.5), a Security_Event; see ``AuthService.change_role``."""
        try:
            return await self.auth.change_role(admin, user_id, role, reason, ip)
        except AuditWriteError:
            raise await self._not_recorded(ACTION_ROLE_CHANGE, _as_uuid(admin), _as_uuid(user_id)) from None

    async def deactivate(
        self, admin: object, user_id: object, reason: object, ip: str | None = None
    ) -> AdminChangeResult:
        """Deactivation (Req 13.4, 13.7): not of yourself or the last active Admin; a Security_Event."""
        try:
            return await self.auth.deactivate(admin, user_id, reason, ip)
        except AuditWriteError:
            raise await self._not_recorded(ACTION_DEACTIVATE, _as_uuid(admin), _as_uuid(user_id)) from None

    # ---------------------------------------------------------------- Entitlements and Credits

    async def grant_entitlement(
        self,
        admin: object,
        user_id: object,
        scope: object,
        *,
        reason: object,
        valid_from: object | None = None,
        valid_until: object | None = None,
        ip: str | None = None,
    ) -> EntitlementRecord:
        """Create an ``admin_grant`` Entitlement for one scope and window (Req 13.1, 13.2)."""
        action = ACTION_ENTITLEMENT_GRANT
        target = _as_uuid(user_id)
        admin_id = await self._require_admin(admin, action, target, ip)
        start, end, window_problems = _window(valid_from, valid_until, self._now())
        problems = [
            *await self._target_problems(target), *_scope_problems(scope), *window_problems, *_reason_problems(reason)
        ]
        if problems:
            raise await self._invalid(action, admin_id, target, ip, problems)
        assert target is not None and isinstance(scope, Scope) and isinstance(reason, str)
        text = reason.strip()

        async def work(tx: AdminTransaction) -> tuple[EntitlementRecord, Mapping[str, Any]]:
            if not await tx.lock_user(target):
                raise _Refused("not_found", USER_NOT_FOUND, 404)
            change = await tx.grant_entitlement(target, scope, valid_from=start, valid_until=end)
            return change.after, {"entitlement_id": str(change.after.id), "before": None,
                                  "after": change.after.snapshot(), "reason": text}

        return await self._commit(action, admin_id, target, ip, work)

    async def revoke_entitlement(
        self, admin: object, user_id: object, entitlement_id: object, *, reason: object, ip: str | None = None
    ) -> EntitlementRecord:
        """Set one of the user's Entitlements to ``revoked`` (Req 13.1, 13.2)."""
        action = ACTION_ENTITLEMENT_REVOKE
        target = _as_uuid(user_id)
        admin_id = await self._require_admin(admin, action, target, ip)
        eid = _as_uuid(entitlement_id) if isinstance(entitlement_id, (str, uuid.UUID)) else None
        problems = [*await self._target_problems(target), *_reason_problems(reason)]
        if eid is None:
            problems.append(FieldProblem("entitlement_id", "not_found", "Entitlement not found."))
        if problems:
            raise await self._invalid(action, admin_id, target, ip, problems)
        assert target is not None and eid is not None and isinstance(reason, str)
        text = reason.strip()

        async def work(tx: AdminTransaction) -> tuple[EntitlementRecord, Mapping[str, Any]]:
            if not await tx.lock_user(target):
                raise _Refused("not_found", USER_NOT_FOUND, 404)
            try:
                change = await tx.revoke_entitlement(target, eid)
            except EntitlementNotFound:
                raise _Refused("entitlement_not_found", "Entitlement not found.", 404) from None
            details: dict[str, Any] = {
                "entitlement_id": str(eid),
                "before": None if change.before is None else change.before.snapshot(),
                "after": change.after.snapshot(),
                "reason": text,
            }
            if not change.changed:
                details["unchanged"] = True
            return change.after, details

        return await self._commit(action, admin_id, target, ip, work)

    async def adjust_credits(
        self, admin: object, user_id: object, amount: object, *, reason: object, ip: str | None = None
    ) -> LedgerChange:
        """Append a signed Credit adjustment (Req 13.1, 13.2); existing entries are never changed."""
        action = ACTION_CREDIT_ADJUST
        target = _as_uuid(user_id)
        admin_id = await self._require_admin(admin, action, target, ip)
        problems = [*await self._target_problems(target), *_amount_problems(amount), *_reason_problems(reason)]
        if problems:
            raise await self._invalid(action, admin_id, target, ip, problems)
        assert target is not None and isinstance(amount, int) and isinstance(reason, str)
        text = reason.strip()

        async def work(tx: AdminTransaction) -> tuple[LedgerChange, Mapping[str, Any]]:
            if not await tx.lock_user(target):
                raise _Refused("not_found", USER_NOT_FOUND, 404)
            change = await tx.adjust_credits(target, amount, actor_id=str(admin_id), reason=text)
            entry = change.entry
            return change, {
                "amount": amount,
                "ledger_entry_id": None if entry is None else entry.id,
                "balance_before": change.balance_before,
                "balance": change.balance,
                "reason": text,
            }

        return await self._commit(action, admin_id, target, ip, work)

    # ---------------------------------------------------------------- users

    def _view(self, account: Account) -> AdminUserView:
        return AdminUserView(
            id=account.id,
            masked_email=mask_address(account_email(account, self.envelope)),
            role=account.role,
            is_active=account.is_active,
            email_verified=account.email_verified_at is not None,
            deletion_state=account.deletion_state,
        )

    async def create_user(
        self,
        admin: object,
        email: object,
        password: object,
        role: object,
        reason: object,
        ip: str | None = None,
    ) -> AdminUserView:
        """Create an account for a regular user or Admin, with an audited action.

        Admin-created accounts remain email-unverified until the recipient follows the
        normal verification link. This avoids treating an address entered by an Admin as
        proof that the new user controls it.
        """
        action = ACTION_USER_CREATE
        admin_id = await self._require_admin(admin, action, None, ip)
        problems: list[FieldProblem] = []
        normalised = normalise_email(email) if isinstance(email, str) else ""
        if not normalised or len(normalised) > MAX_EMAIL_LENGTH or not re.fullmatch(r"[^@\s]{1,64}@[^@\s]+\.[^@\s]+", normalised):
            problems.append(FieldProblem("email", "email_invalid", "Enter a valid email address."))
        password_problem = password_policy.check(password)
        if password_problem is not None:
            problems.append(FieldProblem("password", password_problem.code, password_problem.message))
        role_name = {"regular": "student", "user": "student", "student": "student", "admin": "admin"}.get(role)
        if role_name is None:
            problems.append(FieldProblem("role", "invalid_role", "Choose Regular user or Admin."))
        reason_text = reason.strip() if isinstance(reason, str) else ""
        if not (REASON_MIN_LENGTH <= len(reason_text) <= REASON_MAX_LENGTH):
            problems.append(FieldProblem("reason", "reason_invalid", REASON_MESSAGE))
        elif _EMAIL_IN_TEXT.search(reason_text):
            problems.append(FieldProblem("reason", "reason_contains_email", "The reason must not contain an email address."))
        if problems:
            raise await self._invalid(action, admin_id, None, ip, problems)
        assert normalised and role_name and isinstance(password, str)
        try:
            target = await self.auth.create_user_by_admin(
                admin_id, normalised, password, role_name, reason_text, ip
            )
        except AuditWriteError:
            raise await self._not_recorded(action, admin_id, None) from None
        account = await self._target(target)
        if account is None:
            raise await self._refuse(action, admin_id, target, ip, "not_found", USER_NOT_FOUND, 404)
        return self._view(account)

    async def search_users_by_email(self, admin: object, query: object, ip: str | None = None) -> list[AdminUserView]:
        """Exact, case-insensitive match after trimming; at most 1 user, address masked (Req 13.3)."""
        action = ACTION_USER_SEARCH
        admin_id = await self._require_admin(admin, action, None, ip)
        account: Account | None = None
        if isinstance(query, str):
            normalised = normalise_email(query)
            if normalised and len(normalised) <= MAX_EMAIL_LENGTH:
                account = await self.accounts.get_by_email_hmac(blind_index(normalised, self.index_key))
        await self._record_read(action, admin_id, None if account is None else account.id, ip, matched=account is not None)
        return [] if account is None else [self._view(account)]
    async def user(self, admin: object, user_id: object, ip: str | None = None) -> AdminUserView:
        """One user by id, address masked."""
        action = ACTION_USER_SEARCH
        target = _as_uuid(user_id)
        admin_id = await self._require_admin(admin, action, target, ip)
        account = await self._target(target)
        if account is None:
            raise await self._refuse(action, admin_id, target, ip, "not_found", USER_NOT_FOUND, 404)
        await self._record_read(action, admin_id, account.id, ip, matched=True)
        return self._view(account)

    async def reveal_email(self, admin: object, user_id: object, ip: str | None = None) -> str:
        """The user's full address, returned only after the reveal is audited (Req 13.3)."""
        action = ACTION_EMAIL_REVEAL
        target = _as_uuid(user_id)
        admin_id = await self._require_admin(admin, action, target, ip)
        account = await self._target(target)
        email = None if account is None else account_email(account, self.envelope)
        if account is None or email is None:
            raise await self._refuse(action, admin_id, target, ip, "not_found", USER_NOT_FOUND, 404)
        await self._record_read(action, admin_id, account.id, ip)
        return email

    # ---------------------------------------------------------------- billing review

    async def billing_review(
        self, admin: object, *, include_resolved: bool = False, limit: int = 100, ip: str | None = None
    ) -> list[BillingReviewEntry]:
        """Webhook events that matched no user, Plan or purchase, newest first (Req 9.10)."""
        action = ACTION_BILLING_REVIEW
        admin_id = await self._require_admin(admin, action, None, ip)
        bounded = max(1, min(int(limit), REVIEW_LIMIT_MAX))
        items = await self.store.billing_review(include_resolved=bool(include_resolved), limit=bounded)
        await self._record_read(action, admin_id, None, ip, count=len(items))
        return items

    # ---------------------------------------------------------------- caps

    async def change_cap(
        self, admin: object, cap: object, value: object, *, reason: object, ip: str | None = None
    ) -> CapChangeRecord:
        """Set a cost cap (0 disables it); audited with previous and new value and reason (Req 28.12)."""
        action = ACTION_CAP_CHANGE
        kind = _cap_kind(cap)
        cap_name = None if kind is None else CAP_CONFIG_KEYS[kind]
        admin_id = await self._require_admin(admin, action, cap_name, ip)
        new_usd, problems = _cap_value(value)
        if kind is None:
            problems.insert(0, FieldProblem("cap", "cap_invalid", "Unknown cap."))
        problems.extend(_reason_problems(reason))
        if problems:
            raise await self._invalid(action, admin_id, cap_name, ip, problems)
        assert kind is not None and cap_name is not None and new_usd is not None and isinstance(reason, str)
        text = reason.strip()
        now = self._now()

        async def work(tx: AdminTransaction) -> tuple[CapChangeRecord, Mapping[str, Any]]:
            override = await tx.current_cap(kind)
            previous = override if override is not None else self.caps.base().value(kind)
            record = CapChangeRecord(
                id=uuid.uuid4(), actor_id=str(admin_id), kind=kind, cap_name=cap_name,
                cap_scope=CAP_SCOPE_NAMES[kind], previous_usd=previous, new_usd=new_usd,
                reason=text, changed_at=now,
            )
            await tx.record_cap_change(record)
            return record, {
                "cap_name": cap_name,
                "cap_scope": record.cap_scope,
                "previous_usd": _usd(previous),
                "new_usd": _usd(new_usd),
                "reason": text,
            }

        record = await self._commit(action, admin_id, cap_name, ip, work)
        self.caps.set_override(kind, record.new_usd)
        return record

    # ---------------------------------------------------------------- helpers for other Admin routes (task 11.7)
    # Alerts, Audit_Log, emergency actions, cost reports and conversation reads live in
    # ``api/routers/admin.py`` over their own stores; these keep the same audit rules.

    async def authorize(self, admin: object, action: str, target: object | None = None, ip: str | None = None) -> uuid.UUID:
        """The acting user's id when they are an active Admin; otherwise audit the refusal and raise 403."""
        return await self._require_admin(admin, action, target, ip)

    def entry(
        self, action: str, outcome: Literal["success", "failure"], admin_id: object | None,
        target: object | None, ip: object | None, **details: Any,
    ) -> AuditEntry:
        """An ``admin.*`` entry stamped now (for stores that write it in their own transaction)."""
        return self._entry(action, outcome, admin_id, target, ip, details)

    async def record_read(self, action: str, admin_id: uuid.UUID, target: object | None, ip: object | None, **details: Any) -> None:
        """Audit a read before returning its data; 503 ``not_recorded`` (Admins alerted) when the entry fails."""
        await self._record_read(action, admin_id, target, ip, **details)

    async def record_done(self, action: str, admin_id: uuid.UUID, target: object | None, ip: object | None, **details: Any) -> bool:
        """Success entry for an action that already took effect and cannot be undone.

        Returns False (Admins alerted, Req 20.8) when the entry could not be written.
        """
        try:
            await self._audit(action, "success", admin_id, target, ip, **details)
        except AuditError:
            await self._not_recorded(action, admin_id, target)
            return False
        return True

    async def refuse(
        self, action: str, admin_id: uuid.UUID, target: object | None, ip: object | None,
        code: str, message: str, status: int,
    ) -> AdminActionRejected:
        """Audit a refusal and return the exception to raise."""
        return await self._refuse(action, admin_id, target, ip, code, message, status)

    async def invalid(
        self, action: str, admin_id: uuid.UUID, target: object | None, ip: object | None,
        problems: Sequence[FieldProblem],
    ) -> AdminValidationError:
        """Audit invalid fields and return the :class:`AdminValidationError` to raise."""
        return await self._invalid(action, admin_id, target, ip, problems)

    async def not_recorded(self, action: str, admin_id: object | None, target: object | None) -> AdminActionRejected:
        """Alert Admins that ``action`` was refused because its entry could not be written (503)."""
        return await self._not_recorded(action, admin_id, target)


# =================================================================== in-memory backend


class _MemoryAdminTx:
    """:class:`AdminTransaction` over :class:`InMemoryAdminStore`; entries and cap rows applied at commit."""

    def __init__(self, store: InMemoryAdminStore) -> None:
        self._s = store
        self.entries: list[AuditEntry] = []
        self.cap_changes: list[CapChangeRecord] = []

    async def lock_user(self, user_id: uuid.UUID) -> bool:
        account = await self._s.accounts.get(user_id)
        return account is not None and account.deletion_state != "completed"

    async def grant_entitlement(
        self, user_id: uuid.UUID, scope: Scope, *, valid_from: datetime, valid_until: datetime | None
    ) -> EntitlementChange:
        return self._s.entitlements.grant(
            user_id, scope, source="admin_grant", valid_from=valid_from, valid_until=valid_until
        )

    async def revoke_entitlement(self, user_id: uuid.UUID, entitlement_id: uuid.UUID) -> EntitlementChange:
        return self._s.entitlements.revoke(user_id, entitlement_id)

    async def adjust_credits(self, user_id: uuid.UUID, amount: int, *, actor_id: str, reason: str) -> LedgerChange:
        return self._s.ledger.adjust(user_id, amount, actor_id=actor_id, reason=reason)

    async def current_cap(self, kind: str) -> Decimal | None:
        pending = [c for c in self.cap_changes if c.kind == kind]
        if pending:
            return pending[-1].new_usd
        return self._s.latest_caps().get(kind)

    async def record_cap_change(self, change: CapChangeRecord) -> None:
        self.cap_changes.append(change)

    async def audit(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


class InMemoryAdminStore:
    """:class:`AdminStore` over the in-memory account, Entitlement, ledger, audit and webhook stores (tests).

    Transactions are serialised by one lock. Entitlement and ledger writes go to
    their stores directly and are restored on rollback; audit entries and cap
    changes are applied at commit (reads private store state, so nothing else
    may write to those stores during a transaction). ``webhooks`` supplies the
    billing-review items. Set ``unavailable = True`` to simulate an outage.
    """

    def __init__(
        self,
        *,
        accounts: AccountStore,
        entitlements: InMemoryEntitlementStore | None = None,
        ledger: InMemoryCreditLedger | None = None,
        audit: InMemoryAuditStore | None = None,
        webhooks: InMemoryWebhookStore | None = None,
        clock: Clock = _utc_now,
    ) -> None:
        self.accounts = accounts
        self.entitlements = entitlements if entitlements is not None else InMemoryEntitlementStore(clock=clock)
        self.ledger = ledger if ledger is not None else InMemoryCreditLedger(clock=clock)
        self.audit_log = audit if audit is not None else InMemoryAuditStore()
        self.webhooks = webhooks
        self.cap_changes: list[CapChangeRecord] = []
        self.unavailable = False
        self._tx_lock = asyncio.Lock()

    def _check(self) -> None:
        if self.unavailable:
            raise AuditWriteError("admin store unavailable")

    def latest_caps(self) -> dict[str, Decimal]:
        latest: dict[str, Decimal] = {}
        for change in self.cap_changes:  # in commit order
            latest[change.kind] = change.new_usd
        return latest

    async def audit(self, entry: AuditEntry) -> None:
        self._check()
        await self.audit_log.append(entry)

    async def billing_review(self, *, include_resolved: bool, limit: int) -> list[BillingReviewEntry]:
        if self.webhooks is None:
            return []
        events = self.webhooks.events
        items = [
            BillingReviewEntry(
                event_id=item.event_id,
                event_type=events[item.event_id].type if item.event_id in events else None,
                unmatched_ref=item.unmatched_ref,
                created_at=item.created_at,
            )
            for item in self.webhooks.reviews.values()
        ]
        items.sort(key=lambda i: (i.created_at, i.event_id), reverse=True)
        return items[:limit]

    async def cap_overrides(self) -> dict[str, Decimal]:
        return self.latest_caps()

    def _snapshot(self) -> tuple[Any, ...]:
        ents, led, aud = self.entitlements, self.ledger, self.audit_log
        with ents._lock:
            rows = dict(ents._rows)
        with led._lock:
            ledger = ({k: list(v) for k, v in led._entries.items()}, dict(led._available), led._next_id)
        return rows, ledger, (dict(aud._entries), aud._head)

    def _restore(self, snapshot: tuple[Any, ...]) -> None:
        rows, (entries, available, next_id), (audit_entries, audit_head) = snapshot
        ents, led, aud = self.entitlements, self.ledger, self.audit_log
        with ents._lock:
            ents._rows = rows
        with led._lock:
            led._entries, led._available, led._next_id = entries, available, next_id
        aud._entries, aud._head = audit_entries, audit_head

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AdminTransaction]:
        self._check()
        async with self._tx_lock:
            snapshot = self._snapshot()
            tx = _MemoryAdminTx(self)
            try:
                yield tx
                self._check()
                for entry in tx.entries:  # may fail: everything below is restored
                    await self.audit_log.append(entry)
                self.cap_changes.extend(tx.cap_changes)
            except BaseException:
                self._restore(snapshot)
                raise


# =================================================================== PostgreSQL backend


def _tables() -> tuple[Any, Any, Any, Any]:
    from luim.db.tables import BillingReviewItem, CapChange, User, WebhookEvent

    return User.__table__, CapChange.__table__, BillingReviewItem.__table__, WebhookEvent.__table__


class _SqlAdminTx:
    """:class:`AdminTransaction` in one ``AsyncSession`` transaction."""

    def __init__(self, session: Any, store: SqlAdminStore) -> None:
        self._session = session
        self._ents = store.entitlement_store
        self._ledger = store.ledger
        self._audit = store.audit_log

    async def lock_user(self, user_id: uuid.UUID) -> bool:
        from sqlalchemy import select

        users, _, _, _ = _tables()
        row = (
            await self._session.execute(
                select(users.c.deletion_state).where(users.c.id == user_id).with_for_update(read=True)
            )
        ).one_or_none()
        return row is not None and row.deletion_state != "completed"

    async def grant_entitlement(
        self, user_id: uuid.UUID, scope: Scope, *, valid_from: datetime, valid_until: datetime | None
    ) -> EntitlementChange:
        return await self._ents.grant(
            self._session, user_id, scope, source="admin_grant", valid_from=valid_from, valid_until=valid_until
        )

    async def revoke_entitlement(self, user_id: uuid.UUID, entitlement_id: uuid.UUID) -> EntitlementChange:
        return await self._ents.revoke(self._session, user_id, entitlement_id)

    async def adjust_credits(self, user_id: uuid.UUID, amount: int, *, actor_id: str, reason: str) -> LedgerChange:
        return await self._ledger.adjust(self._session, user_id, amount, actor_id=actor_id, reason=reason)

    async def current_cap(self, kind: str) -> Decimal | None:
        from sqlalchemy import func, select

        _, caps, _, _ = _tables()
        name = CAP_CONFIG_KEYS[kind]
        # Serialise changes of one cap so "previous value" is the value being replaced.
        await self._session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"cap_change:{name}", 0))))
        value = (
            await self._session.execute(
                select(caps.c.new_usd)
                .where(caps.c.cap_name == name)
                .order_by(caps.c.changed_at.desc(), caps.c.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return None if value is None else Decimal(value)

    async def record_cap_change(self, change: CapChangeRecord) -> None:
        from sqlalchemy import insert

        _, caps, _, _ = _tables()
        await self._session.execute(
            insert(caps).values(
                id=change.id,
                actor_id=change.actor_id,
                cap_name=change.cap_name,
                cap_scope=change.cap_scope,
                previous_usd=change.previous_usd,
                new_usd=change.new_usd,
                reason=change.reason,
                changed_at=change.changed_at,
            )
        )

    async def audit(self, entry: AuditEntry) -> None:
        await self._audit.append(self._session, entry)


class SqlAdminStore:
    """:class:`AdminStore` on PostgreSQL (``users``, ``entitlements``, ``credit_ledger``, ``cap_changes``,
    ``billing_review``, ``audit_log``)."""

    def __init__(
        self,
        sessionmaker: Callable[[], Any] | None = None,
        *,
        entitlements: EntitlementStore | None = None,
        ledger: CreditLedger | None = None,
        audit: AuditLog | None = None,
    ) -> None:
        from luim.billing.entitlements import EntitlementStore
        from luim.billing.ledger import CreditLedger
        from luim.security.audit import AuditLog

        self._sessionmaker = sessionmaker
        self.entitlement_store = entitlements or EntitlementStore()
        self.ledger = ledger or CreditLedger()
        self.audit_log = audit or AuditLog()

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from luim.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AdminTransaction]:
        async with self._maker()() as session, session.begin():
            yield _SqlAdminTx(session, self)

    async def audit(self, entry: AuditEntry) -> None:
        async with self._maker()() as session, session.begin():
            await self.audit_log.append(session, entry)

    async def billing_review(self, *, include_resolved: bool, limit: int) -> list[BillingReviewEntry]:
        from sqlalchemy import select

        _, _, review, events = _tables()
        stmt = select(
            review.c.event_id, events.c.type, review.c.unmatched_ref, review.c.created_at, review.c.resolved_at
        ).select_from(review.outerjoin(events, events.c.event_id == review.c.event_id))
        if not include_resolved:
            stmt = stmt.where(review.c.resolved_at.is_(None))
        stmt = stmt.order_by(review.c.created_at.desc(), review.c.event_id).limit(limit)
        async with self._maker()() as session:
            rows = (await session.execute(stmt)).all()
        return [
            BillingReviewEntry(
                event_id=r.event_id, event_type=r.type, unmatched_ref=r.unmatched_ref,
                created_at=r.created_at, resolved_at=r.resolved_at,
            )
            for r in rows
        ]

    async def cap_overrides(self) -> dict[str, Decimal]:
        from sqlalchemy import select

        _, caps, _, _ = _tables()
        stmt = (
            select(caps.c.cap_name, caps.c.new_usd)
            .distinct(caps.c.cap_name)
            .order_by(caps.c.cap_name, caps.c.changed_at.desc(), caps.c.id.desc())
        )
        async with self._maker()() as session:
            rows = (await session.execute(stmt)).all()
        return {
            _CAP_KIND_BY_NAME[r.cap_name]: Decimal(r.new_usd) for r in rows if r.cap_name in _CAP_KIND_BY_NAME
        }
