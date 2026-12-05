"""Admin_Console API (paid-access task 11.7; design "Admin_Console").

Every route declares :data:`luim.api.policies.ADMIN_ONLY` (``Policy(roles={"admin"})``,
Req 13.6): the Access_Gate refuses Learners and Authors with 403 before any
work, and the service checks the role from the database row again. Every
action, accepted or refused, writes an ``admin.*`` (or ``auth.*``) Audit_Log
entry with user ids only (Req 20.4). Reads write their entry before the data
is returned; if it cannot be written the answer is 503 ``not_recorded`` and
Admins are alerted (Req 20.8).

Routes (prefix ``/api/admin``)
    ===========================================  ==============================================
    ``GET /users?email=``                        exact blind-index lookup, 0-1 users, masked (Req 13.3)
    ``GET /users/{id}``                          one user, masked
    ``POST /users/{id}/reveal-email``            full address, after the reveal is audited
    ``PUT /users/{id}/role``                     role change (Req 12.4, 12.5)
    ``POST /users/{id}/deactivate``              deactivation (Req 13.4, 13.7)
    ``POST /entitlements``                       ``admin_grant`` Entitlement (Req 13.1)
    ``POST /entitlements/{id}/revoke``           revoke one Entitlement (Req 13.1)
    ``POST /credits/adjust``                     signed Credit adjustment (Req 13.1)
    ``GET /billing-review``                      unmatched webhook events (Req 9.10)
    ``GET /alerts``, ``POST /alerts/{id}/acknowledge``   Admin alerts (Req 23.1, 23.9)
    ``POST /security/revoke-all-sessions``       every Session platform-wide (Req 23.2)
    ``POST /security/rotate-jwt-key``            new signing key (Req 23.7)
    ``GET /audit``, ``POST /audit/verify``       Audit_Log list and chain check (Req 20.4, 20.5)
    ``GET /cost-reports``, ``GET /cost-reports/{yyyy-mm}``, ``GET .../download``   (Req 28.8)
    ``PUT /caps/{name}``                         cost cap change (Req 28.12)
    ``POST /conversations/{id}/read``            Assistant conversation, with a reason (Req 27.6)
    ===========================================  ==============================================

Errors
    :class:`~luim.admin.service.AdminValidationError` is 422 ``validation_failed``
    with one ``fields`` item per invalid field (``name`` and ``rule``), as the
    other routers do. Other :class:`~luim.accounts.service.AdminActionRejected`
    refusals keep their status and code (403 ``forbidden``, 404 ``not_found``,
    409 ``last_admin`` / ``self_deactivation``, 503 ``not_recorded``). Request
    models only bound sizes and types; the service checks the rules (reason
    10-500 characters, Credit amounts, validity windows, cap values) so each
    invalid field is reported and audited.

Re-authentication (Req 23.2, 23.7)
    The two emergency actions need a re-authentication with password and MFA
    within the previous 5 minutes, bound to the caller's Session. The claim is
    checked through ``app.state.reauth_checker`` (:class:`ReauthChecker`, built
    on ``luim.privacy.reauth``). Without a checker, or when the claim is
    missing, the answer is 403 ``reauth_required`` (audited).

Stores on ``app.state`` (wired by :func:`luim.api.wiring.startup`; tests preset them):
    ``admin_service`` (:class:`AdminService`), ``alert_store``
    (:class:`~luim.security.alerts.AlertStore`), ``audit_reader``
    (:class:`AuditReader`), ``session_manager`` and ``jwt_keyring`` (else the
    Session manager's issuer), ``cost_reports`` (:class:`CostReportSource`,
    task 10.8) and ``assistant_conversations`` (:class:`ConversationReader`,
    task 14.9). A missing required store is a 503; without a cost report source
    the list is empty.
"""

from __future__ import annotations

import inspect
import logging
import re
import uuid
from collections.abc import Awaitable, Mapping, Sequence
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol, TypeVar

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import AllowInfNan, Field, Strict

from luim.access.gate import AccessClaims, require
from luim.access.model import Scope, Subject
from luim.accounts.service import AdminActionRejected, FieldProblem
from luim.accounts.sessions import SessionManager
from luim.admin.service import AdminService, AdminUserView, AdminValidationError, BillingReviewEntry, CapChangeRecord
from luim.api.policies import ADMIN_ONLY
from luim.api.routers.auth import (
    clear_session_cookies,
    client_ip,
    get_access_claims,
    get_session_manager,
    session_manager_from_state,
)
from luim.billing.entitlements import EntitlementRecord
from luim.security.alerts import AlertRecord, AlertStore, AlertStoreError
from luim.security.audit import AuditError, AuditRecord, AuditVerification, format_ts
from luim.security.errors import ApiError, FieldError
from luim.security.validation import StrictModel, bounded_int, bounded_str

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin", tags=["admin"])

NO_STORE = {"Cache-Control": "no-store"}
T = TypeVar("T")

ACTION_ALERT_LIST = "admin.alert_list"
ACTION_ALERT_ACKNOWLEDGE = "admin.alert_acknowledge"
ACTION_AUDIT_LIST = "admin.audit_list"
ACTION_AUDIT_VERIFY = "admin.audit_verify"
ACTION_REVOKE_ALL_SESSIONS = "admin.revoke_all_sessions"
ACTION_ROTATE_JWT_KEY = "admin.rotate_jwt_key"
ACTION_COST_REPORT_LIST = "admin.cost_report_list"
ACTION_COST_REPORT_VIEW = "admin.cost_report_view"
ACTION_COST_REPORT_DOWNLOAD = "admin.cost_report_download"
ACTION_CONVERSATION_READ = "admin.conversation_read"

ADMIN_SERVICE_STATE_ATTR = "admin_service"
ALERT_STORE_STATE_ATTR = "alert_store"
AUDIT_READER_STATE_ATTR = "audit_reader"
REAUTH_CHECKER_STATE_ATTR = "reauth_checker"  # same names as luim.privacy.reauth
REAUTH_SERVICE_STATE_ATTR = "reauth_service"
JWT_KEYRING_STATE_ATTR = "jwt_keyring"
COST_REPORTS_STATE_ATTR = "cost_reports"
CONVERSATIONS_STATE_ATTR = "assistant_conversations"

UNAVAILABLE_MESSAGE = "The Admin_Console is temporarily unavailable. Try again shortly."
REAUTH_MESSAGE = "Sign in again with your password and MFA code (within the last 5 minutes), then retry."
CONVERSATION_REASON_MAX = 500
MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"
FILTER_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:\-]{0,63}$"  # ids and action names; never an address
_EMAIL_IN_TEXT = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

# 422 refusals from the Auth_Service that concern one field.
_FIELD_FOR_CODE: Mapping[str, str] = {"reason_invalid": "reason", "invalid_role": "role"}


# =================================================================== protocols for other tasks' stores


class ReauthChecker(Protocol):
    """Re-authentication claim (:class:`luim.privacy.reauth.ReauthChecker`, task 13.1)."""

    async def is_fresh(self, subject_or_session_id: object, now: object = None) -> bool:
        """Given the access claims: True while this Session's password (+ MFA) claim is under 5 minutes old."""
        ...


class AuditReader(Protocol):
    """Audit_Log reads (:class:`luim.security.audit.SqlAuditReader`, ``InMemoryAuditStore``)."""

    async def entries(
        self,
        *,
        limit: int = 100,
        before_seq: int | None = None,
        action: str | None = None,
        actor_id: str | None = None,
        target_id: str | None = None,
    ) -> list[AuditRecord]: ...

    async def verify(self) -> AuditVerification: ...


class CostReportSource(Protocol):
    """Monthly cost reports (task 10.8, ``luim.billing.cost_report``)."""

    async def months(self) -> list[str]:
        """``YYYY-MM`` of every produced report, newest first."""
        ...

    async def report(self, month: str) -> Mapping[str, Any] | None:
        """The report as JSON-ready values, or None when there is none for ``month``."""
        ...

    async def report_csv(self, month: str) -> str | None:
        """The report as CSV text, or None when there is none for ``month``."""
        ...


class ConversationReader(Protocol):
    """Assistant conversations (:class:`luim.assistant.service.ConversationLog`, task 14.9).

    ``read`` returns a ``Conversation`` (``id``, ``user_id`` (None when anonymous),
    ``created_at``, ``last_message_at``, ``messages`` with ``role``, ``display_text``
    and ``created_at``) or None. Callers authorise first.
    """

    async def read(self, conversation_id: str) -> Any | None: ...


# =================================================================== dependencies


def _unavailable(code: str = "admin_unavailable", message: str = UNAVAILABLE_MESSAGE) -> ApiError:
    return ApiError(503, code, message, headers=NO_STORE)


def get_admin_service(request: Request) -> AdminService:
    service = getattr(request.app.state, ADMIN_SERVICE_STATE_ATTR, None)
    if not isinstance(service, AdminService):
        logger.error("no admin service configured; refusing %s", request.url.path)
        raise _unavailable()
    return service


def get_alert_store(request: Request) -> AlertStore:
    store = getattr(request.app.state, ALERT_STORE_STATE_ATTR, None)
    if store is None:
        logger.error("no alert store configured; refusing %s", request.url.path)
        raise _unavailable()
    return store  # type: ignore[no-any-return]


def get_audit_reader(request: Request) -> AuditReader:
    reader = getattr(request.app.state, AUDIT_READER_STATE_ATTR, None)
    if reader is None or not callable(getattr(reader, "entries", None)) or not callable(getattr(reader, "verify", None)):
        logger.error("no audit reader configured; refusing %s", request.url.path)
        raise _unavailable()
    return reader  # type: ignore[no-any-return]


def get_reauth_checker(request: Request) -> ReauthChecker | None:
    """``app.state.reauth_checker``, else ``app.state.reauth_service.checker()``.

    None makes the emergency actions answer 403 ``reauth_required``.
    """
    state = request.app.state
    checker = getattr(state, REAUTH_CHECKER_STATE_ATTR, None)
    if checker is None:
        make = getattr(getattr(state, REAUTH_SERVICE_STATE_ATTR, None), "checker", None)
        if callable(make):
            try:
                checker = make()
            except Exception as exc:  # noqa: BLE001 - fail closed (403)
                logger.error("re-auth checker unavailable (%s)", type(exc).__name__)
                checker = None
    return checker if callable(getattr(checker, "is_fresh", None)) else None


def get_jwt_keyring(request: Request) -> Any:
    """``app.state.jwt_keyring``, else the Session manager's issuer (the store-backed ``JwtKeyring``)."""
    state = request.app.state
    keyring = getattr(state, JWT_KEYRING_STATE_ATTR, None)
    if keyring is None:
        keyring = getattr(session_manager_from_state(state), "issuer", None)
    if keyring is None or not callable(getattr(keyring, "rotate", None)):
        logger.error("no JWT keyring configured; refusing %s", request.url.path)
        raise _unavailable()
    return keyring


def get_cost_reports(request: Request) -> CostReportSource | None:
    return getattr(request.app.state, COST_REPORTS_STATE_ATTR, None)


def get_conversation_reader(request: Request) -> ConversationReader | None:
    reader = getattr(request.app.state, CONVERSATIONS_STATE_ATTR, None)
    return reader if callable(getattr(reader, "read", None)) else None


# =================================================================== request models

Reason = bounded_str(1000)  # the service checks 10-500 characters and reports the field
UserId = bounded_str(64, min_length=1)
ShortName = bounded_str(32, min_length=1)
ScopeRef = bounded_str(1000)
CapText = bounded_str(32, min_length=1)
StrictInt = Annotated[int, Strict()]
StrictFloat = Annotated[float, Strict(), AllowInfNan(False)]
ListLimit = Annotated[int, Query(ge=1, le=500)]
SeqNumber = bounded_int(ge=1, le=2**62)
PathId = Annotated[str, Path(min_length=1, max_length=64)]
Month = Annotated[str, Path(pattern=MONTH_PATTERN, max_length=7)]


class UserCreateRequest(StrictModel):
    email: bounded_str(1000, min_length=1)
    password: bounded_str(1024, min_length=1)
    role: ShortName
    reason: Reason


class RoleChangeRequest(StrictModel):
    role: ShortName
    reason: Reason


class DeactivateRequest(StrictModel):
    reason: Reason


class ScopeIn(StrictModel):
    kind: ShortName
    ref: ScopeRef | None = None


class EntitlementGrantRequest(StrictModel):
    user_id: UserId
    scope: ScopeIn
    reason: Reason
    valid_from: Annotated[datetime, Field(json_schema_extra={"maxLength": 64})] | None = None
    valid_until: Annotated[datetime, Field(json_schema_extra={"maxLength": 64})] | None = None


class EntitlementRevokeRequest(StrictModel):
    user_id: UserId
    reason: Reason


class CreditAdjustRequest(StrictModel):
    user_id: UserId
    amount: Annotated[int, Strict(), Field(ge=-1000000, le=1000000)]
    reason: Reason


class CapUpdateRequest(StrictModel):
    value: Annotated[int, Strict(), Field(ge=0, le=100000)] | Annotated[float, Strict(), AllowInfNan(False), Field(ge=0, le=100000)] | CapText
    reason: Reason


class ConfirmRequest(StrictModel):
    confirm: Literal[True]


class ConversationReadRequest(StrictModel):
    reason: Reason


# =================================================================== helpers


def _api_error(exc: AdminActionRejected) -> ApiError:
    """The service refusal as the shared error envelope."""
    status = int(getattr(exc, "status", 400))
    code = str(getattr(exc, "code", "admin_action_rejected"))
    fields: list[FieldError] | None = None
    if isinstance(exc, AdminValidationError):
        fields = [FieldError(name=p.field, rule=p.code) for p in exc.problems]
    elif status == 422 and code in _FIELD_FOR_CODE:
        fields = [FieldError(name=_FIELD_FOR_CODE[code], rule=code)]
    return ApiError(status, code, str(exc), fields=fields, headers=NO_STORE)


async def _run(awaitable: Awaitable[T]) -> T:
    try:
        return await awaitable
    except AdminActionRejected as exc:
        raise _api_error(exc) from None


def _json(body: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(jsonable_encoder(body), status_code=status_code, headers=NO_STORE)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _uuid(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def user_view(view: AdminUserView) -> dict[str, Any]:
    return {
        "id": str(view.id),
        "masked_email": view.masked_email,
        "role": view.role,
        "is_active": view.is_active,
        "email_verified": view.email_verified,
        "deletion_state": view.deletion_state,
    }


def entitlement_view(record: EntitlementRecord) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "user_id": str(record.user_id),
        "scope": {"kind": record.scope.kind, "ref": record.scope.ref},
        "source": record.source,
        "status": record.status,
        "valid_from": _iso(record.valid_from),
        "valid_until": _iso(record.valid_until),
    }


def review_view(item: BillingReviewEntry) -> dict[str, Any]:
    return {
        "event_id": item.event_id,
        "event_type": item.event_type,
        "unmatched_ref": item.unmatched_ref,
        "created_at": _iso(item.created_at),
        "resolved_at": _iso(item.resolved_at),
    }


def alert_view(record: AlertRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "kind": record.kind,
        "payload": record.payload,
        "created_at": _iso(record.created_at),
        "email_attempts": record.email_attempts,
        "email_sent_at": _iso(record.email_sent_at),
        "acknowledged_at": _iso(record.acknowledged_at),
        "acknowledged_by": record.acknowledged_by,
    }


def audit_view(record: AuditRecord) -> dict[str, Any]:
    return {
        "seq": record.seq,
        "ts": format_ts(record.ts),
        "actor_id": record.actor_id,
        "target_id": record.target_id,
        "action": record.action,
        "outcome": record.outcome,
        "source_ip": record.source_ip,
        "details": record.details,
        "prev_hash": record.prev_hash,
        "hash": record.hash,
    }


def cap_view(record: CapChangeRecord) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "cap_name": record.cap_name,
        "cap_scope": record.cap_scope,
        "kind": record.kind,
        "previous_usd": None if record.previous_usd is None else str(record.previous_usd),
        "new_usd": str(record.new_usd),
        "reason": record.reason,
        "changed_at": _iso(record.changed_at),
        "actor_id": record.actor_id,
    }


def message_view(message: Any) -> dict[str, Any]:
    """One Assistant message: role, the stored (already redacted) text, time."""
    text = getattr(message, "display_text", None)
    if not isinstance(text, str):
        text = getattr(message, "text", "")
    return {
        "role": getattr(message, "role", None),
        "text": text,
        "created_at": _iso(getattr(message, "created_at", None)),
    }


def _scope(body: ScopeIn) -> Scope | None:
    """A :class:`Scope`, or None (the service reports ``scope`` as invalid)."""
    try:
        return Scope(body.kind, body.ref)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def conversation_reason_problems(reason: str) -> list[FieldProblem]:
    """Req 27.6: a non-empty reason (at most 500 characters, no email address)."""
    text = reason.strip()
    if not text or len(text) > CONVERSATION_REASON_MAX:
        return [FieldProblem("reason", "reason_invalid", f"Give a reason of 1 to {CONVERSATION_REASON_MAX} characters.")]
    if _EMAIL_IN_TEXT.search(text):
        return [FieldProblem("reason", "reason_contains_email", "The reason must not contain an email address.")]
    return []


async def _require_reauth(
    checker: ReauthChecker | None,
    admin: AdminService,
    action: str,
    admin_id: uuid.UUID,
    claims: AccessClaims,
    ip: str | None,
) -> None:
    """403 ``reauth_required`` (audited) unless this Session re-authenticated with MFA in the last 5 minutes.

    Admins always have MFA enrolled (the Access_Gate requires it), so the claim
    covers password and MFA. The access claims bind the check to this Session
    and user.
    """
    ok = False
    if checker is not None and _uuid(claims.user_id) == admin_id:
        try:
            result = checker.is_fresh(claims)
            if inspect.isawaitable(result):
                result = await result
            ok = result is True
        except Exception as exc:  # noqa: BLE001 - fail closed
            logger.error("re-authentication check failed (%s)", type(exc).__name__)
    if not ok:
        raise _api_error(await admin.refuse(action, admin_id, None, ip, "reauth_required", REAUTH_MESSAGE, 403))


# =================================================================== users


@router.post("/users", status_code=201)
async def create_user(
    request: Request,
    body: UserCreateRequest,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
) -> Response:
    """Create a regular user or Admin; verification and MFA remain required by normal auth flows."""
    view = await _run(
        admin.create_user(
            subject.user_id, body.email, body.password, body.role, body.reason, client_ip(request)
        )
    )
    return _json(user_view(view), status_code=201)


@router.get("/users")
async def search_users(
    request: Request,
    email: str = Query(min_length=1, max_length=1000),
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
) -> Response:
    """Exact, case-insensitive address match: 0 or 1 users, address masked (Req 13.3)."""
    found = await _run(admin.search_users_by_email(subject.user_id, email, ip=client_ip(request)))
    return _json({"users": [user_view(v) for v in found]})


@router.get("/users/{user_id}")
async def get_user(
    request: Request,
    user_id: PathId,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
) -> Response:
    view = await _run(admin.user(subject.user_id, user_id, ip=client_ip(request)))
    return _json(user_view(view))


@router.post("/users/{user_id}/reveal-email")
async def reveal_email(
    request: Request,
    user_id: PathId,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
) -> Response:
    """The full address, returned only after the reveal entry is written (Req 13.3)."""
    email = await _run(admin.reveal_email(subject.user_id, user_id, ip=client_ip(request)))
    return _json({"id": user_id, "email": email})


@router.put("/users/{user_id}/role")
async def change_role(
    request: Request,
    user_id: PathId,
    body: RoleChangeRequest,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
) -> Response:
    """Role change; a Security_Event for the target (Req 12.4, 12.5)."""
    result = await _run(admin.change_role(subject.user_id, user_id, body.role, body.reason, client_ip(request)))
    return _json({"status": result.status, "previous_role": result.previous})


@router.post("/users/{user_id}/deactivate")
async def deactivate_user(
    request: Request,
    user_id: PathId,
    body: DeactivateRequest,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
) -> Response:
    """Deactivate an account; not your own or the last active Admin (Req 13.4, 13.7)."""
    result = await _run(admin.deactivate(subject.user_id, user_id, body.reason, client_ip(request)))
    return _json({"status": result.status, "previous": result.previous})


# =================================================================== Entitlements and Credits


@router.post("/entitlements", status_code=201)
async def grant_entitlement(
    request: Request,
    body: EntitlementGrantRequest,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
) -> Response:
    record = await _run(
        admin.grant_entitlement(
            subject.user_id, body.user_id, _scope(body.scope), reason=body.reason,
            valid_from=body.valid_from, valid_until=body.valid_until, ip=client_ip(request),
        )
    )
    return _json(entitlement_view(record), status_code=201)


@router.post("/entitlements/{entitlement_id}/revoke")
async def revoke_entitlement(
    request: Request,
    entitlement_id: PathId,
    body: EntitlementRevokeRequest,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
) -> Response:
    record = await _run(
        admin.revoke_entitlement(subject.user_id, body.user_id, entitlement_id, reason=body.reason, ip=client_ip(request))
    )
    return _json(entitlement_view(record))


@router.post("/credits/adjust")
async def adjust_credits(
    request: Request,
    body: CreditAdjustRequest,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
) -> Response:
    change = await _run(
        admin.adjust_credits(subject.user_id, body.user_id, body.amount, reason=body.reason, ip=client_ip(request))
    )
    entry = change.entry
    return _json({
        "user_id": body.user_id,
        "amount": body.amount,
        "ledger_entry_id": None if entry is None else entry.id,
        "balance_before": change.balance_before,
        "balance": change.balance,
    })


# =================================================================== billing review


@router.get("/billing-review")
async def billing_review(
    request: Request,
    include_resolved: bool = Query(False),
    limit: ListLimit = 100,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
) -> Response:
    """Webhook events that matched no user, Plan or purchase, newest first (Req 9.10)."""
    items = await _run(
        admin.billing_review(subject.user_id, include_resolved=include_resolved, limit=limit, ip=client_ip(request))
    )
    return _json({"items": [review_view(i) for i in items]})


# =================================================================== alerts


@router.get("/alerts")
async def list_alerts(
    request: Request,
    include_acknowledged: bool = Query(False),
    limit: ListLimit = 100,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
    store: AlertStore = Depends(get_alert_store),
) -> Response:
    """Admin alerts, newest first; unacknowledged ones stay listed until acknowledged (Req 23.9)."""
    ip = client_ip(request)
    admin_id = await _run(admin.authorize(subject.user_id, ACTION_ALERT_LIST, None, ip))
    try:
        alerts = await store.list_alerts(include_acknowledged=include_acknowledged, limit=limit)
    except Exception as exc:  # noqa: BLE001 - store outage: 503, no details
        logger.error("alert list failed (%s)", type(exc).__name__)
        raise _unavailable() from None
    await _run(admin.record_read(ACTION_ALERT_LIST, admin_id, None, ip, count=len(alerts)))
    return _json({"alerts": [alert_view(a) for a in alerts]})


@router.post("/alerts/{alert_id}/acknowledge")
async def acknowledge_alert(
    request: Request,
    alert_id: PathId,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
    store: AlertStore = Depends(get_alert_store),
) -> Response:
    """Acknowledge an alert; the change and its audit entry are written together."""
    ip = client_ip(request)
    aid = _uuid(alert_id)
    target = None if aid is None else str(aid)
    admin_id = await _run(admin.authorize(subject.user_id, ACTION_ALERT_ACKNOWLEDGE, target, ip))
    if aid is None:
        raise _api_error(await admin.refuse(ACTION_ALERT_ACKNOWLEDGE, admin_id, None, ip, "not_found", "Alert not found.", 404))
    entry = admin.entry(ACTION_ALERT_ACKNOWLEDGE, "success", admin_id, target, ip, alert_id=target)
    assert entry.ts is not None
    try:
        record = await store.acknowledge(str(aid), str(admin_id), entry.ts, audit=entry)
    except (AlertStoreError, AuditError):
        raise _api_error(await admin.not_recorded(ACTION_ALERT_ACKNOWLEDGE, admin_id, target)) from None
    if record is None:
        raise _api_error(await admin.refuse(ACTION_ALERT_ACKNOWLEDGE, admin_id, target, ip, "not_found", "Alert not found.", 404))
    return _json(alert_view(record))


# =================================================================== emergency actions


@router.post("/security/revoke-all-sessions")
async def revoke_all_sessions(
    request: Request,
    body: ConfirmRequest,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    claims: AccessClaims = Depends(get_access_claims),
    admin: AdminService = Depends(get_admin_service),
    manager: SessionManager = Depends(get_session_manager),
    reauth: ReauthChecker | None = Depends(get_reauth_checker),
) -> Response:
    """Revoke every Session platform-wide, the caller's included (Req 23.2). Needs re-auth + MFA."""
    ip = client_ip(request)
    action = ACTION_REVOKE_ALL_SESSIONS
    admin_id = await _run(admin.authorize(subject.user_id, action, None, ip))
    await _require_reauth(reauth, admin, action, admin_id, claims, ip)
    try:
        result = await manager.revoke_platform_wide()
    except Exception as exc:  # noqa: BLE001 - nothing (or not everything) was committed: report, retry
        logger.error("emergency revoke-all failed (%s)", type(exc).__name__)
        raise _api_error(
            await admin.refuse(action, admin_id, None, ip, "revoke_failed", "The Sessions could not be revoked. Try again.", 503)
        ) from None
    count = len(result.session_ids)
    # The revocation is committed and must stand; a failed entry alerts the Admins instead.
    recorded = await admin.record_done(action, admin_id, None, ip, sessions_revoked=count, propagated=result.propagated)
    response = _json({"sessions_revoked": count, "recorded": recorded})
    clear_session_cookies(response)
    return response


@router.post("/security/rotate-jwt-key")
async def rotate_jwt_key(
    request: Request,
    body: ConfirmRequest,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    claims: AccessClaims = Depends(get_access_claims),
    admin: AdminService = Depends(get_admin_service),
    keyring: Any = Depends(get_jwt_keyring),
    reauth: ReauthChecker | None = Depends(get_reauth_checker),
) -> Response:
    """Sign new tokens with a fresh key; the old one verifies for the grace period (Req 23.7, 16.6).

    Only the new ``kid`` is returned and recorded, never key material.
    """
    ip = client_ip(request)
    action = ACTION_ROTATE_JWT_KEY
    admin_id = await _run(admin.authorize(subject.user_id, action, None, ip))
    await _require_reauth(reauth, admin, action, admin_id, claims, ip)
    try:
        kid = await keyring.rotate()
    except Exception as exc:  # noqa: BLE001 - never log key material; the class name is enough
        logger.error("JWT key rotation failed (%s)", type(exc).__name__)
        raise _api_error(
            await admin.refuse(action, admin_id, None, ip, "rotation_failed", "The key could not be rotated. Try again.", 503)
        ) from None
    recorded = await admin.record_done(action, admin_id, None, ip, kid=str(kid))
    return _json({"rotated": True, "kid": str(kid), "recorded": recorded})


# =================================================================== Audit_Log


@router.get("/audit")
async def list_audit(
    request: Request,
    limit: ListLimit = 100,
    before_seq: SeqNumber | None = Query(None),
    action: str | None = Query(None, pattern=FILTER_PATTERN, max_length=64),
    actor_id: str | None = Query(None, pattern=FILTER_PATTERN, max_length=64),
    target_id: str | None = Query(None, pattern=FILTER_PATTERN, max_length=64),
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
    reader: AuditReader = Depends(get_audit_reader),
) -> Response:
    """Audit_Log entries, newest first; page with ``before_seq`` (Req 20.4)."""
    ip = client_ip(request)
    admin_id = await _run(admin.authorize(subject.user_id, ACTION_AUDIT_LIST, None, ip))
    try:
        records = await reader.entries(
            limit=limit, before_seq=before_seq, action=action, actor_id=actor_id, target_id=target_id
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("audit list failed (%s)", type(exc).__name__)
        raise _unavailable() from None
    filters = {k: v for k, v in (("action", action), ("actor_id", actor_id), ("target_id", target_id)) if v}
    await _run(admin.record_read(ACTION_AUDIT_LIST, admin_id, None, ip, count=len(records), filters=filters))
    entries = [audit_view(r) for r in records]
    next_before = records[-1].seq if len(records) == limit else None
    return _json({"entries": entries, "next_before_seq": next_before})


@router.post("/audit/verify")
async def verify_audit(
    request: Request,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
    reader: AuditReader = Depends(get_audit_reader),
) -> Response:
    """Recompute the hash chain: the count verified, or the first failing sequence number (Req 20.5)."""
    ip = client_ip(request)
    admin_id = await _run(admin.authorize(subject.user_id, ACTION_AUDIT_VERIFY, None, ip))
    try:
        result = await reader.verify()
    except Exception as exc:  # noqa: BLE001
        logger.error("audit verification failed to run (%s)", type(exc).__name__)
        raise _unavailable() from None
    body = {"ok": result.ok, "verified": result.verified, "failed_seq": result.failed_seq, "reason": result.reason}
    await _run(admin.record_read(ACTION_AUDIT_VERIFY, admin_id, None, ip, **body))
    return _json(body)


# =================================================================== cost reports


@router.get("/cost-reports")
async def list_cost_reports(
    request: Request,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
    source: CostReportSource | None = Depends(get_cost_reports),
) -> Response:
    """Months with a cost report; empty until the report job (task 10.8) is wired (Req 28.8)."""
    ip = client_ip(request)
    admin_id = await _run(admin.authorize(subject.user_id, ACTION_COST_REPORT_LIST, None, ip))
    months: Sequence[str] = []
    if source is not None:
        try:
            months = list(await source.months())
        except Exception as exc:  # noqa: BLE001
            logger.error("cost report list failed (%s)", type(exc).__name__)
            raise _unavailable() from None
    await _run(admin.record_read(ACTION_COST_REPORT_LIST, admin_id, None, ip, count=len(months)))
    return _json({"months": [str(m) for m in months], "available": source is not None})


async def _cost_report_source(
    source: CostReportSource | None, admin: AdminService, action: str, admin_id: uuid.UUID, month: str, ip: str | None
) -> CostReportSource:
    """The source, or 503 ``cost_reports_unavailable`` (audited) until task 10.8 wires one."""
    if source is None:
        raise _api_error(await admin.refuse(
            action, admin_id, month, ip, "cost_reports_unavailable", "Cost reports are not available yet.", 503
        ))
    return source


async def _no_report(admin: AdminService, action: str, admin_id: uuid.UUID, month: str, ip: str | None) -> ApiError:
    return _api_error(await admin.refuse(action, admin_id, month, ip, "not_found", "There is no cost report for that month.", 404))


@router.get("/cost-reports/{month}")
async def view_cost_report(
    request: Request,
    month: Month,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
    source: CostReportSource | None = Depends(get_cost_reports),
) -> Response:
    ip = client_ip(request)
    action = ACTION_COST_REPORT_VIEW
    admin_id = await _run(admin.authorize(subject.user_id, action, month, ip))
    reports = await _cost_report_source(source, admin, action, admin_id, month, ip)
    try:
        report = await reports.report(month)
    except Exception as exc:  # noqa: BLE001
        logger.error("cost report read failed (%s)", type(exc).__name__)
        raise _unavailable() from None
    if report is None:
        raise await _no_report(admin, action, admin_id, month, ip)
    await _run(admin.record_read(action, admin_id, month, ip, month=month))
    return _json({"month": month, "report": dict(report)})


@router.get("/cost-reports/{month}/download")
async def download_cost_report(
    request: Request,
    month: Month,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
    source: CostReportSource | None = Depends(get_cost_reports),
) -> Response:
    """The report as a CSV attachment."""
    ip = client_ip(request)
    action = ACTION_COST_REPORT_DOWNLOAD
    admin_id = await _run(admin.authorize(subject.user_id, action, month, ip))
    reports = await _cost_report_source(source, admin, action, admin_id, month, ip)
    try:
        text = await reports.report_csv(month)
    except Exception as exc:  # noqa: BLE001
        logger.error("cost report export failed (%s)", type(exc).__name__)
        raise _unavailable() from None
    if text is None:
        raise await _no_report(admin, action, admin_id, month, ip)
    await _run(admin.record_read(action, admin_id, month, ip, month=month))
    return Response(
        content=text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={**NO_STORE, "Content-Disposition": f'attachment; filename="cost-report-{month}.csv"'},
    )


# =================================================================== caps


@router.put("/caps/{name}")
async def update_cap(
    request: Request,
    name: PathId,
    body: CapUpdateRequest,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
) -> Response:
    """Set a cost cap in USD (0 disables it); applies to the next check (Req 28.7, 28.12)."""
    record = await _run(admin.change_cap(subject.user_id, name, body.value, reason=body.reason, ip=client_ip(request)))
    return _json(cap_view(record))


# =================================================================== conversations


@router.post("/conversations/{conversation_id}/read")
async def read_conversation(
    request: Request,
    conversation_id: PathId,
    body: ConversationReadRequest,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    admin: AdminService = Depends(get_admin_service),
    reader: ConversationReader | None = Depends(get_conversation_reader),
) -> Response:
    """An Assistant conversation for an Admin who gives a reason; the read is audited first (Req 27.6)."""
    ip = client_ip(request)
    action = ACTION_CONVERSATION_READ
    cid = _uuid(conversation_id)
    admin_id = await _run(admin.authorize(subject.user_id, action, None, ip))
    problems = conversation_reason_problems(body.reason)
    if problems:
        raise _api_error(await admin.invalid(action, admin_id, None, ip, problems))
    if reader is None:
        raise _api_error(await admin.refuse(
            action, admin_id, None, ip, "conversations_unavailable", "Assistant conversations are not available.", 503
        ))
    conversation = None
    if cid is not None:
        try:
            conversation = await reader.read(str(cid))
        except Exception as exc:  # noqa: BLE001 - store or key failure: 503, no details
            logger.error("conversation read failed (%s)", type(exc).__name__)
            raise _unavailable() from None
    if conversation is None:
        raise _api_error(await admin.refuse(action, admin_id, None, ip, "not_found", "Conversation not found.", 404))
    owner = getattr(conversation, "user_id", None)
    owner_id = None if owner is None else str(owner)
    # Req 27.6: Admin id, owner id, reason and UTC time are recorded before anything is returned.
    await _run(admin.record_read(
        action, admin_id, owner_id, ip,
        conversation_id=str(cid), owner_id=owner_id or "anonymous", reason=body.reason.strip(),
    ))
    return _json({
        "id": str(cid),
        "owner_id": owner_id,
        "anonymous": owner_id is None,
        "created_at": _iso(getattr(conversation, "created_at", None)),
        "last_message_at": _iso(getattr(conversation, "last_message_at", None)),
        "messages": [message_view(m) for m in getattr(conversation, "messages", ()) or ()],
    })


__all__ = [
    "ACTION_ALERT_ACKNOWLEDGE",
    "ACTION_ALERT_LIST",
    "ACTION_AUDIT_LIST",
    "ACTION_AUDIT_VERIFY",
    "ACTION_CONVERSATION_READ",
    "ACTION_COST_REPORT_DOWNLOAD",
    "ACTION_COST_REPORT_LIST",
    "ACTION_COST_REPORT_VIEW",
    "ACTION_REVOKE_ALL_SESSIONS",
    "ACTION_ROTATE_JWT_KEY",
    "AuditReader",
    "ConversationReader",
    "CostReportSource",
    "ReauthChecker",
    "conversation_reason_problems",
    "get_admin_service",
    "get_alert_store",
    "get_audit_reader",
    "get_conversation_reader",
    "get_cost_reports",
    "get_jwt_keyring",
    "get_reauth_checker",
    "router",
]
