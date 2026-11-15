"""Admin alert dispatch: Admin_Console row, Audit_Log entry and email (Req 20.8, 23.1, 23.9, 28.6).

Raising an alert (:meth:`AlertDispatcher.send_alert`)
    1. The payload is sanitised (:func:`sanitize_payload`): users appear by id only.
       Values under PII or secret keys are replaced, and email addresses, IPv4
       addresses, API keys and JWTs inside strings are replaced. Floats become
       strings (the Audit_Log refuses floats).
    2. One transaction inserts the ``admin_alerts`` row and appends an
       ``alert.raised`` Audit_Log entry, so every alert is audited (Req 23.1).
    3. If that transaction fails, the out-of-band path runs (below).
    4. With ``deliver_inline=True`` (the beat worker) the first email attempt is
       made at once; otherwise the next beat tick (every minute) makes it.

    :class:`AlertDispatcher` satisfies :class:`ddi_ai.billing.caps.AlertSink`
    (``await send_alert(kind, payload)``); :meth:`webhook_failure_alert` adapts it
    to the ``WebhookService(alert=...)`` callback.

Email delivery (Req 23.1, 23.9)
    Every active Admin (role ``admin``, active, not being deleted) gets a plain
    text mail through :class:`ddi_ai.accounts.mailer.Mailer`. An alert gets the
    first attempt plus up to 3 retries (:data:`MAX_EMAIL_ATTEMPTS` = 4), due at
    :data:`EMAIL_ATTEMPT_OFFSETS` (0, 2, 6, 12 min) after the alert was raised,
    so with the per-minute beat all retries fall within 15 minutes. Before
    sending, the attempt is claimed with a compare-and-set on ``email_attempts``
    so concurrent workers never send the same attempt twice. An attempt
    succeeds only when every Admin address accepted the mail; a retry goes to
    all of them again. Each failed attempt is audited (``alert.email_failed``).
    Acknowledged alerts get no further mail. The row stays in the Admin_Console
    until acknowledged whatever the delivery outcome.

Out-of-band path (Req 20.8)
    Used when the alert row or its audit entry cannot be written, and directly by
    :meth:`AlertDispatcher.audit_write_failed` (an audit write for a sensitive
    action failed, so the Audit_Log cannot be relied on). It needs no database:

    * a CRITICAL log line with the kind and the sanitised payload;
    * one email attempt to the Admin addresses (looked up if possible, else the
      addresses this process last looked up successfully);
    * the alert is pushed to the Redis out-of-band queue
      (:class:`RedisOutOfBandQueue`). :meth:`AlertDispatcher.flush_out_of_band`
      (beat tick) later writes it to ``admin_alerts`` with its original time and
      email state, so it appears in the Admin_Console and retries continue.

Stores
    :class:`AlertStore` (:class:`InMemoryAlertStore`, :class:`SqlAlertStore`),
    :class:`AdminRecipients` (:class:`StaticAdminRecipients`,
    :class:`SqlAdminRecipients`) and :class:`OutOfBandQueue`
    (:class:`InMemoryOutOfBandQueue`, :class:`RedisOutOfBandQueue`).

Logs carry alert ids, kinds and exception class names, never addresses.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Protocol

from ddi_ai.accounts.mailer import MailerUnavailable, MailMessage
from ddi_ai.config.schema import DEFAULT_APP_NAME
from ddi_ai.security.audit import AuditEntry, InMemoryAuditStore
from ddi_ai.security.redactor import API_KEY_RE, IPV4_RE, JWT_RE, REDACTED, is_sensitive_key

if TYPE_CHECKING:  # pragma: no cover
    import redis

    from ddi_ai.accounts.mailer import Mailer
    from ddi_ai.security.audit import AuditLog
    from ddi_ai.security.crypto import Envelope

__all__ = [
    "ACTION_ALERT_EMAIL_FAILED",
    "ACTION_ALERT_RAISED",
    "ALERT_ACTOR",
    "EMAIL_ATTEMPT_OFFSETS",
    "KIND_AUDIT_WRITE_FAILED",
    "KIND_WEBHOOK_PROCESSING_FAILED",
    "MAX_EMAIL_ATTEMPTS",
    "AdminRecipients",
    "AlertDispatcher",
    "AlertError",
    "AlertPayloadError",
    "AlertRecord",
    "AlertStore",
    "AlertStoreError",
    "InMemoryAlertStore",
    "InMemoryOutOfBandQueue",
    "OutOfBandQueue",
    "RedisOutOfBandQueue",
    "SqlAdminRecipients",
    "SqlAlertStore",
    "StaticAdminRecipients",
    "build_alert_email",
    "email_due",
    "email_failed_entry",
    "raised_entry",
    "sanitize_payload",
    "valid_kind",
]

logger = logging.getLogger(__name__)

ALERT_ACTOR = "system"  # same actor id as ddi_ai.billing.ledger.SYSTEM_ACTOR
ACTION_ALERT_RAISED = "alert.raised"
ACTION_ALERT_EMAIL_FAILED = "alert.email_failed"
KIND_AUDIT_WRITE_FAILED = "audit_write_failed"
KIND_WEBHOOK_PROCESSING_FAILED = "webhook_processing_failed"

# First attempt plus 3 retries (Req 23.9), all within 15 minutes given a 1-minute beat.
EMAIL_ATTEMPT_OFFSETS: tuple[timedelta, ...] = (
    timedelta(0),
    timedelta(minutes=2),
    timedelta(minutes=6),
    timedelta(minutes=12),
)
MAX_EMAIL_ATTEMPTS = len(EMAIL_ATTEMPT_OFFSETS)
DUE_BATCH = 100
OOB_QUEUE_KEY = "ddi:alerts:oob"
OOB_QUEUE_TTL_S = 7 * 24 * 3600

KIND_MAX = 64  # admin_alerts.kind is VARCHAR(64)
_KIND_RE = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")  # the Audit_Log's own email check
_PII_KEY_FRAGMENTS: tuple[str, ...] = (
    "email",
    "phone",
    "address",  # also ip_address, mail_address
    "displayname",
    "fullname",
    "firstname",
    "lastname",
    "useragent",
    "sourceip",
    "clientip",
    "remoteip",
)
_PII_KEY_WORDS = frozenset({"ip", "ips"})
_SEGMENT_RE = re.compile(r"[A-Za-z]+|[0-9]+")
MAX_STRING = 500
MAX_ITEMS = 100
MAX_DEPTH = 8
EMAIL_REDACTED = "[email redacted]"
IP_REDACTED = "[ip redacted]"


# --- errors ---------------------------------------------------------------------------------


class AlertError(Exception):
    """Base class for alert errors."""


class AlertPayloadError(AlertError, ValueError):
    """The kind or payload is not acceptable."""


class AlertStoreError(AlertError):
    """The alert row (or its audit entry) could not be written or read."""


# --- time -------------------------------------------------------------------------------------


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _utc(at: datetime) -> datetime:
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise AlertPayloadError("timestamps must be timezone-aware datetimes")
    return at.astimezone(UTC)


def _iso(at: datetime) -> str:
    return _utc(at).isoformat(timespec="seconds").replace("+00:00", "Z")


# --- payload sanitising ---------------------------------------------------------------------


def valid_kind(kind: object) -> str:
    if not isinstance(kind, str) or not _KIND_RE.match(kind):
        raise AlertPayloadError(f"alert kind must match [a-z][a-z0-9_.]* and be at most {KIND_MAX} characters")
    return kind


def _is_pii_key(key: str) -> bool:
    compact = re.sub(r"[^a-z0-9]", "", key.lower())
    if any(fragment in compact for fragment in _PII_KEY_FRAGMENTS):
        return True
    return not {s.lower() for s in _SEGMENT_RE.findall(key)}.isdisjoint(_PII_KEY_WORDS)


def _clean_text(text: str) -> str:
    text = _EMAIL_RE.sub(EMAIL_REDACTED, text)
    text = JWT_RE.sub(REDACTED, text)
    text = API_KEY_RE.sub(REDACTED, text)
    text = IPV4_RE.sub(IP_REDACTED, text)
    return text[:MAX_STRING]


def _clean(value: Any, depth: int) -> Any:
    if depth > MAX_DEPTH:
        return REDACTED
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, float | Decimal):
        return str(value)
    if isinstance(value, datetime):
        return _iso(value) if value.tzinfo is not None else value.isoformat()
    if isinstance(value, date | uuid.UUID):
        return str(value)
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in list(value.items())[:MAX_ITEMS]:
            name = _clean_text(key if isinstance(key, str) else str(key))
            if isinstance(key, str) and (is_sensitive_key(key) or _is_pii_key(key)):
                out[name] = REDACTED if item not in (None, "") else item
            else:
                out[name] = _clean(item, depth + 1)
        return out
    if isinstance(value, list | tuple | set | frozenset):
        items = sorted(value, key=str) if isinstance(value, set | frozenset) else list(value)
        return [_clean(item, depth + 1) for item in items[:MAX_ITEMS]]
    return _clean_text(str(value))


def sanitize_payload(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    """Plain-JSON copy of ``payload`` with PII and secrets removed (see the module docstring)."""
    if payload is None:
        return {}
    if not isinstance(payload, Mapping):
        raise AlertPayloadError("alert payload must be a mapping")
    return _clean(payload, 0)


# --- records and audit entries ----------------------------------------------------------------


@dataclass(frozen=True)
class AlertRecord:
    """One ``admin_alerts`` row."""

    id: str
    kind: str
    payload: dict[str, Any]
    created_at: datetime
    email_attempts: int = 0
    email_sent_at: datetime | None = None
    acknowledged_at: datetime | None = None
    acknowledged_by: str | None = None

    def snapshot(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "payload": self.payload,
            "created_at": _iso(self.created_at),
            "email_attempts": self.email_attempts,
            "email_sent_at": None if self.email_sent_at is None else _iso(self.email_sent_at),
        }


def email_due(record: AlertRecord, now: datetime) -> bool:
    """Whether the next email attempt of ``record`` should be made at ``now``."""
    if record.email_sent_at is not None or record.acknowledged_at is not None:
        return False
    if record.email_attempts >= MAX_EMAIL_ATTEMPTS:
        return False
    return _utc(now) >= _utc(record.created_at) + EMAIL_ATTEMPT_OFFSETS[record.email_attempts]


def raised_entry(record: AlertRecord, **extra: Any) -> AuditEntry:
    """``alert.raised`` Audit_Log entry (Req 23.1)."""
    return AuditEntry(
        action=ACTION_ALERT_RAISED,
        outcome="success",
        actor_id=ALERT_ACTOR,
        target_id=record.id,
        details={"alert_id": record.id, "kind": record.kind, "payload": record.payload, **extra},
        ts=record.created_at,
    )


def email_failed_entry(record: AlertRecord, attempt: int, error: str, now: datetime) -> AuditEntry:
    """``alert.email_failed`` Audit_Log entry for one failed delivery attempt (Req 23.9)."""
    return AuditEntry(
        action=ACTION_ALERT_EMAIL_FAILED,
        outcome="failure",
        actor_id=ALERT_ACTOR,
        target_id=record.id,
        details={
            "alert_id": record.id,
            "kind": record.kind,
            "attempt": attempt,
            "max_attempts": MAX_EMAIL_ATTEMPTS,
            "error": _clean_text(error)[:100],
            "final": attempt >= MAX_EMAIL_ATTEMPTS,
        },
        ts=now,
    )


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def build_alert_email(record: AlertRecord, to: str, *, app_name: str = DEFAULT_APP_NAME) -> MailMessage:
    """Plain-text alert mail; the payload is already PII-free."""
    subject = _one_line(f"[{app_name}] Admin alert: {record.kind}")[:200]
    lines = [
        f"An alert was raised on {_one_line(app_name)}. It stays in the Admin_Console until an Admin acknowledges it.",
        "",
        f"Type: {record.kind}",
        f"Raised at (UTC): {_iso(record.created_at)}",
        f"Alert id: {record.id}",
        "",
        "Details:",
    ]
    for key in sorted(record.payload):
        lines.append(f"  {key}: {json.dumps(record.payload[key], sort_keys=True)}")
    return MailMessage(to=to, subject=subject, body="\n".join(lines) + "\n")


# --- ports --------------------------------------------------------------------------------------


class AlertStore(Protocol):
    async def create(self, record: AlertRecord, audit: AuditEntry) -> AlertRecord:
        """Insert the row and append ``audit`` atomically; an existing id is returned unchanged."""
        ...

    async def claim_attempt(self, alert_id: str, seen_attempts: int) -> bool:
        """``email_attempts += 1`` if it still equals ``seen_attempts`` and the alert is unsent and unacknowledged."""
        ...

    async def mark_sent(self, alert_id: str, at: datetime) -> None: ...

    async def pending_email(self, limit: int) -> list[AlertRecord]:
        """Unsent, unacknowledged alerts with attempts left, oldest first."""
        ...

    async def audit(self, entry: AuditEntry) -> None:
        """Append one Audit_Log entry in its own transaction."""
        ...

    async def list_alerts(self, *, include_acknowledged: bool, limit: int) -> list[AlertRecord]:
        """Admin_Console list, newest first; unacknowledged alerts only unless ``include_acknowledged``."""
        ...

    async def acknowledge(
        self, alert_id: str, admin_id: str, at: datetime, audit: AuditEntry | None = None
    ) -> AlertRecord | None:
        """Mark the alert acknowledged (the first acknowledgement is kept) and append ``audit`` atomically.

        Returns the row after the change, or ``None`` when there is no such alert (nothing written).
        """
        ...


class AdminRecipients(Protocol):
    async def addresses(self) -> list[str]:
        """Email addresses of every active Admin."""
        ...


class OutOfBandQueue(Protocol):
    def push(self, item: Mapping[str, Any]) -> None: ...

    def pop(self, limit: int) -> list[dict[str, Any]]: ...


# --- dispatcher ---------------------------------------------------------------------------------


class AlertDispatcher:
    """Raises Admin alerts and delivers their email (see the module docstring).

    ``mailer`` / ``recipients`` may be ``None`` in processes that only record
    alerts (API, billing worker); the beat worker, which has both, sends the mail.
    """

    def __init__(
        self,
        store: AlertStore,
        mailer: Mailer | None = None,
        recipients: AdminRecipients | None = None,
        *,
        out_of_band: OutOfBandQueue | None = None,
        app_name: str = DEFAULT_APP_NAME,
        deliver_inline: bool = False,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.store = store
        self.mailer = mailer
        self.recipients = recipients
        self.out_of_band = out_of_band
        self.app_name = app_name
        self.deliver_inline = deliver_inline
        self.clock = clock
        self._known_addresses: list[str] = []

    # AlertSink

    async def send_alert(self, kind: str, payload: Mapping[str, Any]) -> AlertRecord | None:
        """Record the alert (row + audit) and, inline or on the next tick, email it.

        Returns the stored record, or ``None`` when it went out of band.
        Never raises for a store or mail failure.
        """
        record = AlertRecord(
            id=str(uuid.uuid4()),
            kind=valid_kind(kind),
            payload=sanitize_payload(payload),
            created_at=_utc(self.clock()),
        )
        try:
            stored = await self.store.create(record, raised_entry(record))
        except Exception as exc:  # noqa: BLE001 - every failure takes the out-of-band path
            await self._out_of_band(record, reason=f"alert_not_recorded:{type(exc).__name__}")
            return None
        if self.deliver_inline:
            try:
                await self.deliver(stored)
            except Exception as exc:  # noqa: BLE001 - the beat tick retries
                logger.error("alert %s first email attempt not made (%s)", stored.id, type(exc).__name__)
        return stored

    def webhook_failure_alert(self, *, retries: int | None = None) -> Callable[[str, str], Awaitable[None]]:
        """``WebhookService(alert=...)`` callback: one alert per event that failed its last retry."""

        async def alert(event_id: str, error: str) -> None:
            payload: dict[str, Any] = {"event_id": event_id, "error": error}
            if retries is not None:
                payload["retries"] = retries
            await self.send_alert(KIND_WEBHOOK_PROCESSING_FAILED, payload)

        return alert

    async def audit_write_failed(
        self,
        action: str,
        *,
        actor_id: str | None = None,
        target_id: str | None = None,
        error: str | None = None,
    ) -> None:
        """Out-of-band alert for a sensitive action whose audit write failed (Req 20.8). Never raises."""
        try:
            record = AlertRecord(
                id=str(uuid.uuid4()),
                kind=KIND_AUDIT_WRITE_FAILED,
                payload=sanitize_payload(
                    {"action": action, "actor_id": actor_id, "target_id": target_id, "error": error}
                ),
                created_at=_utc(self.clock()),
            )
            await self._out_of_band(record, reason="audit_write_failed")
        except Exception as exc:  # noqa: BLE001 - last line of defence
            logger.critical(
                "ALERT audit write failed for %s; alert could not be raised (%s)", action, type(exc).__name__
            )

    # Delivery

    async def _addresses(self) -> list[str]:
        if self.recipients is None:
            if self._known_addresses:
                return list(self._known_addresses)
            raise MailerUnavailable("no Admin recipient source configured")
        try:
            found = sorted(set(await self.recipients.addresses()))
        except Exception:
            if self._known_addresses:
                logger.warning("Admin addresses not looked up; using the last known list")
                return list(self._known_addresses)
            raise
        self._known_addresses = found
        return found

    async def _send_all(self, record: AlertRecord) -> None:
        if self.mailer is None:
            raise MailerUnavailable("no mailer configured")
        addresses = await self._addresses()
        if not addresses:
            raise MailerUnavailable("no active Admin has an email address")
        failures = 0
        last: Exception | None = None
        for address in addresses:
            try:
                await self.mailer.send(build_alert_email(record, address, app_name=self.app_name))
            except Exception as exc:  # noqa: BLE001 - try every Admin, then report
                failures += 1
                last = exc
        if last is not None:
            raise MailerUnavailable(f"{failures} of {len(addresses)} alert mails failed ({type(last).__name__})")

    async def deliver(self, record: AlertRecord, now: datetime | None = None) -> bool:
        """Make the next email attempt of ``record``; ``True`` when every Admin was mailed."""
        if self.mailer is None:
            return False  # leave the attempt to a process that can send mail
        at = _utc(now or self.clock())
        if not await self.store.claim_attempt(record.id, record.email_attempts):
            return False  # sent, acknowledged or claimed by another worker
        attempt = record.email_attempts + 1
        try:
            await self._send_all(record)
        except Exception as exc:  # noqa: BLE001
            error = exc.args[0] if isinstance(exc, MailerUnavailable) and exc.args else type(exc).__name__
            logger.warning(
                "alert %s email attempt %d/%d failed (%s)",
                record.id, attempt, MAX_EMAIL_ATTEMPTS, type(exc).__name__,
            )
            await self._audit_safely(email_failed_entry(record, attempt, str(error), at))
            if attempt >= MAX_EMAIL_ATTEMPTS:
                logger.error(
                    "alert %s: email not delivered after %d attempts; it stays in the Admin_Console",
                    record.id, attempt,
                )
            return False
        try:
            await self.store.mark_sent(record.id, at)
        except Exception as exc:  # noqa: BLE001 - mail went out; a later retry may repeat it
            logger.error("alert %s mailed but not marked sent (%s)", record.id, type(exc).__name__)
        return True

    async def retry_due(self, now: datetime | None = None) -> int:
        """Make every due email attempt (beat tick); returns the number of alerts delivered."""
        if self.mailer is None:
            return 0
        at = _utc(now or self.clock())
        delivered = 0
        for record in await self.store.pending_email(DUE_BATCH):
            if not email_due(record, at):
                continue
            try:
                delivered += int(await self.deliver(record, at))
            except Exception as exc:  # noqa: BLE001 - one alert must not block the others
                logger.error("alert %s email attempt not made (%s)", record.id, type(exc).__name__)
        return delivered

    async def _audit_safely(self, entry: AuditEntry) -> None:
        try:
            await self.store.audit(entry)
        except Exception as exc:  # noqa: BLE001
            logger.critical(
                "ALERT audit entry %s for %s not written (%s)", entry.action, entry.target_id, type(exc).__name__
            )

    # Out-of-band path

    async def _out_of_band(self, record: AlertRecord, *, reason: str) -> None:
        logger.critical(
            "ALERT %s id=%s (out-of-band: %s) at %s: %s",
            record.kind, record.id, reason, _iso(record.created_at), json.dumps(record.payload, sort_keys=True),
        )
        attempts = 0
        sent_at: datetime | None = None
        if self.mailer is not None:
            attempts = 1
            try:
                await self._send_all(record)
                sent_at = _utc(self.clock())
            except Exception as exc:  # noqa: BLE001
                logger.critical(
                    "ALERT %s id=%s: out-of-band email failed (%s)", record.kind, record.id, type(exc).__name__
                )
        item = {
            **record.snapshot(),
            "email_attempts": attempts,
            "email_sent_at": None if sent_at is None else _iso(sent_at),
            "reason": reason,
        }
        if self.out_of_band is None:
            logger.critical(
                "ALERT %s id=%s: no out-of-band queue; the alert exists in the logs only", record.kind, record.id
            )
            return
        try:
            self.out_of_band.push(item)
        except Exception as exc:  # noqa: BLE001
            logger.critical(
                "ALERT %s id=%s: out-of-band queue unavailable (%s)", record.kind, record.id, type(exc).__name__
            )

    async def flush_out_of_band(self, limit: int = DUE_BATCH) -> int:
        """Write queued out-of-band alerts to ``admin_alerts`` (beat tick); returns the count written."""
        if self.out_of_band is None:
            return 0
        try:
            items = self.out_of_band.pop(limit)
        except Exception as exc:  # noqa: BLE001 - try again next tick
            logger.error("out-of-band alert queue not read (%s)", type(exc).__name__)
            return 0
        written = 0
        for index, item in enumerate(items):
            try:
                record = _record_from_item(item)
            except (KeyError, TypeError, ValueError):
                logger.critical("malformed out-of-band alert dropped")
                continue
            extra = {"out_of_band": True, "reason": _clean_text(str(item.get("reason", "")))[:100]}
            try:
                await self.store.create(record, raised_entry(record, **extra))
            except Exception as exc:  # noqa: BLE001 - keep it (and the rest) for the next tick
                logger.error("out-of-band alert %s not written yet (%s)", record.id, type(exc).__name__)
                for pending in items[index:]:
                    try:
                        self.out_of_band.push(pending)
                    except Exception as push_exc:  # noqa: BLE001
                        logger.critical(
                            "ALERT out-of-band alert %s lost from the queue (%s): %s",
                            pending.get("id"), type(push_exc).__name__, json.dumps(pending, sort_keys=True),
                        )
                break
            written += 1
        return written


def _parse_ts(value: Any) -> datetime | None:
    if value is None:
        return None
    return _utc(datetime.fromisoformat(str(value).replace("Z", "+00:00")))


def _record_from_item(item: Mapping[str, Any]) -> AlertRecord:
    payload = item["payload"]
    if not isinstance(payload, Mapping):
        raise ValueError("payload must be a mapping")
    created = _parse_ts(item["created_at"])
    if created is None:
        raise ValueError("created_at is required")
    return AlertRecord(
        id=str(uuid.UUID(str(item["id"]))),
        kind=valid_kind(item["kind"]),
        payload=sanitize_payload(payload),
        created_at=created,
        email_attempts=min(max(int(item.get("email_attempts", 0)), 0), MAX_EMAIL_ATTEMPTS),
        email_sent_at=_parse_ts(item.get("email_sent_at")),
    )


# --- in-memory backends -------------------------------------------------------------------------


class InMemoryAlertStore:
    """:class:`AlertStore` in memory; ``audit_log`` is an :class:`InMemoryAuditStore`.

    Set ``unavailable = True`` to make every call fail like a database outage.
    """

    def __init__(self, audit_log: InMemoryAuditStore | None = None) -> None:
        self.audit_log = audit_log if audit_log is not None else InMemoryAuditStore()
        self.alerts: dict[str, AlertRecord] = {}
        self.unavailable = False
        self._lock = asyncio.Lock()

    def _check(self) -> None:
        if self.unavailable:
            raise AlertStoreError("alert store unavailable")

    async def create(self, record: AlertRecord, audit: AuditEntry) -> AlertRecord:
        async with self._lock:
            self._check()
            existing = self.alerts.get(record.id)
            if existing is not None:
                return existing
            await self.audit_log.append(audit)  # raises before the row is stored: both or neither
            self.alerts[record.id] = record
            return record

    async def claim_attempt(self, alert_id: str, seen_attempts: int) -> bool:
        async with self._lock:
            self._check()
            row = self.alerts.get(alert_id)
            if (
                row is None
                or row.email_attempts != seen_attempts
                or row.email_sent_at is not None
                or row.acknowledged_at is not None
            ):
                return False
            self.alerts[alert_id] = replace(row, email_attempts=row.email_attempts + 1)
            return True

    async def mark_sent(self, alert_id: str, at: datetime) -> None:
        async with self._lock:
            self._check()
            row = self.alerts.get(alert_id)
            if row is not None and row.email_sent_at is None:
                self.alerts[alert_id] = replace(row, email_sent_at=at)

    async def pending_email(self, limit: int) -> list[AlertRecord]:
        async with self._lock:
            self._check()
            rows = [
                r
                for r in self.alerts.values()
                if r.email_sent_at is None and r.acknowledged_at is None and r.email_attempts < MAX_EMAIL_ATTEMPTS
            ]
            return sorted(rows, key=lambda r: r.created_at)[:limit]

    async def audit(self, entry: AuditEntry) -> None:
        self._check()
        await self.audit_log.append(entry)

    async def list_alerts(self, *, include_acknowledged: bool, limit: int) -> list[AlertRecord]:
        async with self._lock:
            self._check()
            rows = [r for r in self.alerts.values() if include_acknowledged or r.acknowledged_at is None]
            return sorted(rows, key=lambda r: (r.created_at, r.id), reverse=True)[: max(0, limit)]

    async def acknowledge(
        self, alert_id: str, admin_id: str, at: datetime, audit: AuditEntry | None = None
    ) -> AlertRecord | None:
        """Admin_Console acknowledgement (``POST /api/admin/alerts/{id}/acknowledge``)."""
        async with self._lock:
            self._check()
            row = self.alerts.get(alert_id)
            if row is None:
                return None
            if audit is not None:
                await self.audit_log.append(audit)  # raises before the row changes: both or neither
            if row.acknowledged_at is None:
                row = replace(row, acknowledged_at=_utc(at), acknowledged_by=admin_id)
                self.alerts[alert_id] = row
            return row


@dataclass
class StaticAdminRecipients:
    """Fixed address list (tests, development). Set ``fail = True`` to simulate a lookup failure."""

    addresses_list: list[str] = field(default_factory=list)
    fail: bool = False

    async def addresses(self) -> list[str]:
        if self.fail:
            raise AlertStoreError("recipient lookup failed")
        return list(self.addresses_list)


class InMemoryOutOfBandQueue:
    """Per-process :class:`OutOfBandQueue` (tests)."""

    def __init__(self) -> None:
        self.items: deque[dict[str, Any]] = deque()
        self.unavailable = False
        self._lock = threading.Lock()

    def push(self, item: Mapping[str, Any]) -> None:
        data = json.loads(json.dumps(dict(item)))
        with self._lock:
            if self.unavailable:
                raise ConnectionError("out-of-band queue unavailable")
            self.items.append(data)

    def pop(self, limit: int) -> list[dict[str, Any]]:
        with self._lock:
            out: list[dict[str, Any]] = []
            while self.items and len(out) < limit:
                out.append(self.items.popleft())
            return out


# --- Redis out-of-band queue ----------------------------------------------------------------


class RedisOutOfBandQueue:
    """:class:`OutOfBandQueue` on a Redis list (``ddi:alerts:oob``, 7-day TTL)."""

    def __init__(
        self,
        client: redis.Redis | None = None,
        *,
        url: str | None = None,
        key: str = OOB_QUEUE_KEY,
        socket_timeout: float = 2.0,
    ) -> None:
        if (client is None) == (url is None):
            raise ValueError("pass exactly one of client or url")
        if client is None:
            import redis as redis_lib

            client = redis_lib.Redis.from_url(
                url, socket_timeout=socket_timeout, socket_connect_timeout=socket_timeout
            )
        self.client = client
        self.key = key

    def push(self, item: Mapping[str, Any]) -> None:
        pipe = self.client.pipeline(transaction=True)
        pipe.rpush(self.key, json.dumps(dict(item), sort_keys=True))
        pipe.expire(self.key, OOB_QUEUE_TTL_S)
        pipe.execute()

    def pop(self, limit: int) -> list[dict[str, Any]]:
        raw = self.client.lpop(self.key, limit) or []
        out: list[dict[str, Any]] = []
        for entry in raw:
            try:
                value = json.loads(entry)
            except (TypeError, ValueError):
                logger.critical("malformed out-of-band alert entry dropped")
                continue
            if isinstance(value, dict):
                out.append(value)
        return out


# --- PostgreSQL backends ------------------------------------------------------------------------


def _default_sessionmaker() -> Callable[[], Any]:
    from ddi_ai.db.session import get_async_sessionmaker

    return get_async_sessionmaker()


class SqlAlertStore:
    """``admin_alerts`` on PostgreSQL; each call is its own short transaction."""

    def __init__(self, sessionmaker: Callable[[], Any] | None = None, *, audit_log: AuditLog | None = None) -> None:
        self._sessionmaker = sessionmaker
        self._audit_log = audit_log

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            self._sessionmaker = _default_sessionmaker()
        return self._sessionmaker

    def _audit(self) -> AuditLog:
        if self._audit_log is None:
            from ddi_ai.security.audit import AuditLog

            self._audit_log = AuditLog()
        return self._audit_log

    @staticmethod
    def _table() -> Any:
        from ddi_ai.db.tables import AdminAlert

        return AdminAlert.__table__

    @staticmethod
    def _record(r: Any) -> AlertRecord:
        return AlertRecord(
            id=str(r.id),
            kind=r.kind,
            payload=dict(r.payload or {}),
            created_at=_utc(r.created_at),
            email_attempts=int(r.email_attempts),
            email_sent_at=None if r.email_sent_at is None else _utc(r.email_sent_at),
            acknowledged_at=None if r.acknowledged_at is None else _utc(r.acknowledged_at),
            acknowledged_by=r.acknowledged_by,
        )

    async def create(self, record: AlertRecord, audit: AuditEntry) -> AlertRecord:
        from sqlalchemy import select
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        from sqlalchemy.exc import SQLAlchemyError

        from ddi_ai.security.audit import AuditError

        t = self._table()
        stmt = (
            pg_insert(t)
            .values(
                id=uuid.UUID(record.id),
                kind=record.kind,
                payload=record.payload,
                created_at=record.created_at,
                email_attempts=record.email_attempts,
                email_sent_at=record.email_sent_at,
            )
            .on_conflict_do_nothing(index_elements=[t.c.id])
            .returning(t.c.id)
        )
        try:
            async with self._maker()() as session, session.begin():
                inserted = (await session.execute(stmt)).one_or_none()
                if inserted is None:  # already written (an out-of-band retry)
                    row = (await session.execute(select(t).where(t.c.id == uuid.UUID(record.id)))).one()
                    return self._record(row)
                await self._audit().append(session, audit)
        except (SQLAlchemyError, AuditError, OSError) as exc:
            raise AlertStoreError(f"alert not recorded ({type(exc).__name__})") from exc
        return record

    async def claim_attempt(self, alert_id: str, seen_attempts: int) -> bool:
        from sqlalchemy import update

        t = self._table()
        stmt = (
            update(t)
            .where(
                t.c.id == uuid.UUID(alert_id),
                t.c.email_attempts == seen_attempts,
                t.c.email_sent_at.is_(None),
                t.c.acknowledged_at.is_(None),
            )
            .values(email_attempts=t.c.email_attempts + 1)
            .returning(t.c.id)
        )
        async with self._maker()() as session, session.begin():
            return (await session.execute(stmt)).one_or_none() is not None

    async def mark_sent(self, alert_id: str, at: datetime) -> None:
        from sqlalchemy import update

        t = self._table()
        stmt = update(t).where(t.c.id == uuid.UUID(alert_id), t.c.email_sent_at.is_(None)).values(email_sent_at=at)
        async with self._maker()() as session, session.begin():
            await session.execute(stmt)

    async def pending_email(self, limit: int) -> list[AlertRecord]:
        from sqlalchemy import select

        t = self._table()
        stmt = (
            select(t)
            .where(
                t.c.email_sent_at.is_(None),
                t.c.acknowledged_at.is_(None),
                t.c.email_attempts < MAX_EMAIL_ATTEMPTS,
            )
            .order_by(t.c.created_at)
            .limit(limit)
        )
        async with self._maker()() as session:
            rows = (await session.execute(stmt)).all()
        return [self._record(r) for r in rows]

    async def audit(self, entry: AuditEntry) -> None:
        async with self._maker()() as session, session.begin():
            await self._audit().append(session, entry)

    async def list_alerts(self, *, include_acknowledged: bool, limit: int) -> list[AlertRecord]:
        from sqlalchemy import select

        t = self._table()
        stmt = select(t)
        if not include_acknowledged:
            stmt = stmt.where(t.c.acknowledged_at.is_(None))
        stmt = stmt.order_by(t.c.created_at.desc(), t.c.id.desc()).limit(max(0, limit))
        async with self._maker()() as session:
            rows = (await session.execute(stmt)).all()
        return [self._record(r) for r in rows]

    async def acknowledge(
        self, alert_id: str, admin_id: str, at: datetime, audit: AuditEntry | None = None
    ) -> AlertRecord | None:
        from sqlalchemy import select, update
        from sqlalchemy.exc import SQLAlchemyError

        from ddi_ai.security.audit import AuditError

        try:
            aid = uuid.UUID(str(alert_id))
        except ValueError:
            return None
        t = self._table()
        try:
            async with self._maker()() as session, session.begin():
                row = (await session.execute(select(t).where(t.c.id == aid).with_for_update())).one_or_none()
                if row is None:
                    return None
                record = self._record(row)
                if record.acknowledged_at is None:
                    at = _utc(at)
                    await session.execute(
                        update(t).where(t.c.id == aid).values(acknowledged_at=at, acknowledged_by=admin_id)
                    )
                    record = replace(record, acknowledged_at=at, acknowledged_by=admin_id)
                if audit is not None:
                    await self._audit().append(session, audit)
        except (SQLAlchemyError, AuditError, OSError) as exc:
            raise AlertStoreError(f"acknowledgement not recorded ({type(exc).__name__})") from exc
        return record


class SqlAdminRecipients:
    """Addresses of active Admins, decrypted from ``users.email_ct``."""

    def __init__(self, sessionmaker: Callable[[], Any], envelope: Envelope) -> None:
        self._maker = sessionmaker
        self._envelope = envelope

    async def addresses(self) -> list[str]:
        from sqlalchemy import select

        from ddi_ai.accounts.service import EMAIL_CATEGORY
        from ddi_ai.db.tables import User
        from ddi_ai.security.crypto import aad

        t = User.__table__
        stmt = select(t.c.id, t.c.email_ct).where(t.c.role == "admin", t.c.is_active.is_(True), t.c.deletion_state.is_(None))
        async with self._maker() as session:
            rows = (await session.execute(stmt)).all()
        found: list[str] = []
        for row in rows:
            m = row._mapping
            address: str | None = None
            if m["email_ct"] is not None:
                try:
                    address = self._envelope.decrypt_text(
                        EMAIL_CATEGORY, bytes(m["email_ct"]), aad("users", "email_ct", m["id"])
                    )
                except Exception as exc:  # noqa: BLE001 - one bad row must not stop the others
                    logger.error("Admin %s address not decrypted (%s)", m["id"], type(exc).__name__)
            if address:
                found.append(address)
        return found
