"""USD spend caps for Program_Builder generation and the Assistant (Req 11.6, 11.11, 27.2, 27.3, 28.6, 28.7).

Caps
    ============== ======================================== ======= ==================
    kind           config key                               period  scope_id
    ============== ======================================== ======= ==================
    gen_user       billing.monthly_caps_usd.per_user        month   user id
    gen_platform   billing.monthly_caps_usd.platform        month   ``platform``
    asst_user      assistant.caps_usd.user_day              day     user id
    asst_ip        assistant.caps_usd.anon_ip_day           day     blind index of IP
    asst_platform  assistant.caps_usd.platform_month        month   ``platform``
    ============== ======================================== ======= ==================

    Periods are UTC calendar days (``YYYY-MM-DD``) and months (``YYYY-MM``), the
    ``cost_usage.period`` format. Spend is kept per ``(kind, scope_id, period)``
    in ``cost_usage`` with 6 decimal places, rounded up so it is never under-counted.

Decision (:func:`cap_state`)
    * no value configured (``None``) -> ``unset``: the activity is refused (Req 11.6)
    * value ``0``                    -> ``disabled``: the activity is refused (Req 27.2)
    * spend >= value                 -> ``reached``: refused until an Admin raises the cap
      above current spend or the period resets (Req 28.7)
    * otherwise                      -> ``ok``

    An activity is allowed only while every applicable cap is ``ok``: a user's
    generation needs ``gen_user`` and ``gen_platform``; an Assistant LLM call needs
    ``asst_user`` (signed in) or ``asst_ip`` (anonymous) plus ``asst_platform``.

Alerts (Req 28.6, 28.7)
    After spend is recorded, each cap whose total first reaches 80% (``cap_80``)
    or 100% (``cap_100``) of a configured non-zero value sends one alert. The
    ``alerted_80`` / ``alerted_100`` flags are flipped with a compare-and-set
    before sending, so concurrent recorders send at most one alert per cap per
    period. Payloads carry the cap name, kind, scope id (a user id, ``platform``
    or an IP blind index, never an address), period, spend and cap value.

    Alerts go to an :class:`AlertSink`. The Admin_Console row and email delivery
    belong to ``ddi_ai.security.alerts`` (task 11.5); any object with an async
    ``send_alert(kind, payload)`` method can be passed here. A sink failure is
    logged and does not undo the recorded spend.

Backends
    :class:`InMemoryCostUsageStore` (tests, DB-less development) and
    :class:`SqlCostUsageStore` (``cost_usage``, each call its own short
    transaction) implement :class:`CostUsageStore`.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import Any, Literal, Protocol

__all__ = [
    "ALERT_FRACTION",
    "CAP_CONFIG_KEYS",
    "CAP_KINDS",
    "CAP_PERIODS",
    "PLATFORM_SCOPE_ID",
    "AlertSink",
    "CapDecision",
    "CapError",
    "CapKind",
    "CapLimits",
    "CapRefused",
    "CapService",
    "CapState",
    "CapStatus",
    "CapValueError",
    "CostUsageStore",
    "InMemoryAlertSink",
    "InMemoryCostUsageStore",
    "SqlCostUsageStore",
    "UsageRow",
    "cap_state",
    "parse_usd",
    "period_key",
    "period_kind",
    "reset_time",
    "to_usd",
]

logger = logging.getLogger(__name__)

CapKind = Literal["gen_user", "gen_platform", "asst_user", "asst_ip", "asst_platform"]
PeriodKind = Literal["day", "month"]
CapState = Literal["ok", "unset", "disabled", "reached"]
AlertLevel = Literal[80, 100]

# Same values as ddi_ai.db.tables.COST_USAGE_SCOPES (not imported: keep the model SQLAlchemy-free).
CAP_KINDS: tuple[str, ...] = ("gen_user", "gen_platform", "asst_user", "asst_ip", "asst_platform")
CAP_PERIODS: Mapping[str, PeriodKind] = {
    "gen_user": "month",
    "gen_platform": "month",
    "asst_user": "day",
    "asst_ip": "day",
    "asst_platform": "month",
}
CAP_CONFIG_KEYS: Mapping[str, str] = {
    "gen_user": "billing.monthly_caps_usd.per_user",
    "gen_platform": "billing.monthly_caps_usd.platform",
    "asst_user": "assistant.caps_usd.user_day",
    "asst_ip": "assistant.caps_usd.anon_ip_day",
    "asst_platform": "assistant.caps_usd.platform_month",
}
PLATFORM_SCOPE_ID = "platform"
ALERT_FRACTION = Decimal("0.8")
USD_QUANTUM = Decimal("0.000001")  # cost_usage.usd is NUMERIC(14, 6)
SCOPE_ID_MAX = 128  # cost_usage.scope_id is VARCHAR(128)


# --- errors ---------------------------------------------------------------------------


class CapError(Exception):
    """Base class for cap errors."""


class CapValueError(CapError, ValueError):
    """An argument is invalid (kind, scope id, amount or timestamp)."""


class CapRefused(CapError):
    """The activity is refused by a cap; ``status`` names the cap, its state and reset time."""

    def __init__(self, status: CapStatus) -> None:
        self.status = status
        super().__init__(
            f"{status.name} {status.state}: spend {status.spent} USD, cap "
            f"{'unset' if status.cap is None else f'{status.cap} USD'}, resets {status.resets_at.isoformat()}"
        )


# --- time and money -----------------------------------------------------------------------


def _utc(now: datetime) -> datetime:
    if not isinstance(now, datetime):
        raise CapValueError("now must be a datetime")
    if now.tzinfo is None or now.utcoffset() is None:
        raise CapValueError("now must be timezone-aware")
    return now.astimezone(UTC)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def period_kind(kind: str) -> PeriodKind:
    """``day`` or ``month`` for a cap kind (``day`` / ``month`` are accepted as-is)."""
    if kind in ("day", "month"):
        return kind  # type: ignore[return-value]
    try:
        return CAP_PERIODS[kind]
    except KeyError:
        raise CapValueError(f"unknown cap kind {kind!r}") from None


def period_key(kind: str, now: datetime) -> str:
    """``cost_usage.period`` for ``now``: ``YYYY-MM-DD`` (daily caps) or ``YYYY-MM`` (monthly caps), UTC."""
    at = _utc(now)
    return at.strftime("%Y-%m-%d") if period_kind(kind) == "day" else at.strftime("%Y-%m")


def reset_time(kind: str, now: datetime) -> datetime:
    """When the period containing ``now`` ends: next 00:00 UTC, or 00:00 UTC on the 1st of next month (Req 27.3, 28.7)."""
    at = _utc(now)
    if period_kind(kind) == "day":
        midnight = at.replace(hour=0, minute=0, second=0, microsecond=0)
        return midnight + timedelta(days=1)
    year, month = (at.year + 1, 1) if at.month == 12 else (at.year, at.month + 1)
    return datetime(year, month, 1, tzinfo=UTC)


def parse_usd(value: object, name: str = "usd") -> Decimal:
    """Exact non-negative Decimal from Decimal, int, str or float (floats via ``str``, so 0.1 -> 0.1)."""
    if isinstance(value, bool):
        raise CapValueError(f"{name} must be a number")
    try:
        if isinstance(value, Decimal):
            amount = value
        elif isinstance(value, (int, str)):
            amount = Decimal(value)
        elif isinstance(value, float):
            amount = Decimal(str(value))
        else:
            raise CapValueError(f"{name} must be a number")
    except InvalidOperation:
        raise CapValueError(f"{name} must be a number") from None
    if not amount.is_finite():
        raise CapValueError(f"{name} must be finite")
    if amount < 0:
        raise CapValueError(f"{name} must not be negative")
    return amount


def to_usd(value: object, name: str = "usd") -> Decimal:
    """:func:`parse_usd` rounded up to 6 decimal places, the stored precision (Req 27.4)."""
    return parse_usd(value, name).quantize(USD_QUANTUM, rounding=ROUND_CEILING)


def _scope_id(value: object) -> str:
    text = str(value) if value is not None else ""
    if not text or len(text) > SCOPE_ID_MAX:
        raise CapValueError(f"scope_id must be 1-{SCOPE_ID_MAX} characters")
    return text


def _kind(value: object) -> str:
    if value not in CAP_KINDS:
        raise CapValueError(f"unknown cap kind {value!r}")
    return str(value)


# --- pure model ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CapLimits:
    """Cap values in USD; ``None`` means not configured (refuses), ``0`` disables."""

    gen_user: Decimal | None = None
    gen_platform: Decimal | None = None
    asst_user: Decimal | None = None
    asst_ip: Decimal | None = None
    asst_platform: Decimal | None = None

    def __post_init__(self) -> None:
        for kind in CAP_KINDS:
            value = getattr(self, kind)
            if value is not None:
                object.__setattr__(self, kind, parse_usd(value, CAP_CONFIG_KEYS[kind]))

    def value(self, kind: str) -> Decimal | None:
        return getattr(self, _kind(kind))

    @classmethod
    def from_config(cls, config: Any) -> CapLimits:
        """Read the five caps from ``AppConfig`` (``billing.monthly_caps_usd``, ``assistant.caps_usd``)."""
        gen = config.billing.monthly_caps_usd
        asst = config.assistant.caps_usd
        return cls(
            gen_user=gen.per_user,
            gen_platform=gen.platform,
            asst_user=asst.user_day,
            asst_ip=asst.anon_ip_day,
            asst_platform=asst.platform_month,
        )


def cap_state(cap: Decimal | None, spent: Decimal) -> CapState:
    """``unset`` / ``disabled`` / ``reached`` refuse; ``ok`` allows (see module docstring)."""
    if cap is None:
        return "unset"
    if cap == 0:
        return "disabled"
    if spent >= cap:
        return "reached"
    return "ok"


@dataclass(frozen=True)
class CapStatus:
    """One cap evaluated for one scope and period."""

    kind: str
    scope_id: str
    period: str
    cap: Decimal | None
    spent: Decimal
    state: CapState
    resets_at: datetime

    @property
    def allowed(self) -> bool:
        return self.state == "ok"

    @property
    def name(self) -> str:
        """Config key naming the cap, e.g. ``billing.monthly_caps_usd.per_user``."""
        return CAP_CONFIG_KEYS[self.kind]


@dataclass(frozen=True)
class CapDecision:
    """All caps applicable to an activity; allowed only when every one is ``ok``."""

    statuses: tuple[CapStatus, ...]

    @property
    def allowed(self) -> bool:
        return all(s.allowed for s in self.statuses)

    @property
    def blocking(self) -> CapStatus | None:
        """The first refusing cap (user / IP scope before platform), or ``None``."""
        return next((s for s in self.statuses if not s.allowed), None)

    def raise_if_refused(self) -> None:
        status = self.blocking
        if status is not None:
            raise CapRefused(status)


@dataclass(frozen=True)
class UsageRow:
    """One ``cost_usage`` row (a missing row reads as zero spend, no alerts sent)."""

    scope: str
    scope_id: str
    period: str
    usd: Decimal = Decimal(0)
    alerted_80: bool = False
    alerted_100: bool = False

    def alerted(self, level: AlertLevel) -> bool:
        return self.alerted_80 if level == 80 else self.alerted_100


def alert_threshold(cap: Decimal, level: AlertLevel) -> Decimal:
    return cap * ALERT_FRACTION if level == 80 else cap


def due_alert_levels(cap: Decimal | None, row: UsageRow) -> list[AlertLevel]:
    """Levels whose threshold ``row.usd`` has reached and that have not been sent this period."""
    if cap is None or cap <= 0:
        return []
    levels: list[AlertLevel] = [80, 100]
    return [lvl for lvl in levels if row.usd >= alert_threshold(cap, lvl) and not row.alerted(lvl)]


# --- ports --------------------------------------------------------------------------------


class CostUsageStore(Protocol):
    async def get(self, scope: str, scope_id: str, period: str) -> UsageRow: ...

    async def add(self, scope: str, scope_id: str, period: str, usd: Decimal) -> UsageRow:
        """Add ``usd`` to the row (creating it at 0) and return the new totals, atomically."""
        ...

    async def mark_alerted(self, scope: str, scope_id: str, period: str, level: AlertLevel) -> bool:
        """Set the level's flag; ``True`` only for the caller that flipped it from false."""
        ...


class AlertSink(Protocol):
    """Admin alert dispatch (``ddi_ai.security.alerts``, task 11.5, provides the real one)."""

    async def send_alert(self, kind: str, payload: Mapping[str, Any]) -> None: ...


@dataclass
class InMemoryAlertSink:
    """Collects alerts in ``sent`` (tests and DB-less development)."""

    sent: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def send_alert(self, kind: str, payload: Mapping[str, Any]) -> None:
        self.sent.append((kind, dict(payload)))


# --- service ------------------------------------------------------------------------------


Scope = tuple[str, str]  # (cap kind, scope id)


class CapService:
    """Checks caps before an activity and records spend after it, sending 80% / 100% alerts.

    ``limits`` may be a :class:`CapLimits` or a zero-argument callable returning
    one, so Admin cap changes (``PUT /caps/{name}``) take effect on the next check.
    """

    def __init__(
        self,
        store: CostUsageStore,
        limits: CapLimits | Callable[[], CapLimits],
        *,
        alerts: AlertSink | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.store = store
        self._limits = limits
        self.alerts = alerts
        self.clock = clock

    def limits(self) -> CapLimits:
        return self._limits() if callable(self._limits) else self._limits

    # Scopes

    @staticmethod
    def generation_scopes(user_id: object) -> list[Scope]:
        return [("gen_user", _scope_id(user_id)), ("gen_platform", PLATFORM_SCOPE_ID)]

    @staticmethod
    def assistant_scopes(*, user_id: object | None = None, ip_key: str | None = None) -> list[Scope]:
        """Signed-in users are capped by user id, anonymous visitors by IP blind index (Req 27.2)."""
        if (user_id is None) == (ip_key is None):
            raise CapValueError("give exactly one of user_id or ip_key")
        own = ("asst_user", _scope_id(user_id)) if user_id is not None else ("asst_ip", _scope_id(ip_key))
        return [own, ("asst_platform", PLATFORM_SCOPE_ID)]

    # Checks

    def _status(self, limits: CapLimits, kind: str, scope_id: str, row: UsageRow, at: datetime) -> CapStatus:
        cap = limits.value(kind)
        return CapStatus(
            kind=kind,
            scope_id=scope_id,
            period=row.period,
            cap=cap,
            spent=row.usd,
            state=cap_state(cap, row.usd),
            resets_at=reset_time(kind, at),
        )

    async def check(self, scopes: Iterable[Scope], now: datetime | None = None) -> CapDecision:
        at = _utc(now or self.clock())
        limits = self.limits()
        statuses = []
        for kind, scope_id in scopes:
            kind = _kind(kind)
            sid = _scope_id(scope_id)
            row = await self.store.get(kind, sid, period_key(kind, at))
            statuses.append(self._status(limits, kind, sid, row, at))
        return CapDecision(tuple(statuses))

    async def check_generation(self, user_id: object, now: datetime | None = None) -> CapDecision:
        """May this user start or continue a Program_Builder step (Req 11.6, 11.11)?"""
        return await self.check(self.generation_scopes(user_id), now)

    async def check_assistant(
        self, *, user_id: object | None = None, ip_key: str | None = None, now: datetime | None = None
    ) -> CapDecision:
        """May the Assistant call the LLM for this user or IP (Req 27.2)?"""
        return await self.check(self.assistant_scopes(user_id=user_id, ip_key=ip_key), now)

    # Recording

    async def record(self, scopes: Iterable[Scope], usd: object, now: datetime | None = None) -> CapDecision:
        """Add ``usd`` to every scope's current period, send due alerts and return the new statuses."""
        amount = to_usd(usd)
        at = _utc(now or self.clock())
        limits = self.limits()
        statuses = []
        for kind, scope_id in scopes:
            kind = _kind(kind)
            sid = _scope_id(scope_id)
            period = period_key(kind, at)
            if amount > 0:
                row = await self.store.add(kind, sid, period, amount)
            else:
                row = await self.store.get(kind, sid, period)
            status = self._status(limits, kind, sid, row, at)
            statuses.append(status)
            for level in due_alert_levels(status.cap, row):
                if await self.store.mark_alerted(kind, sid, period, level):
                    await self._send(level, status)
        return CapDecision(tuple(statuses))

    async def record_generation(self, user_id: object, usd: object, now: datetime | None = None) -> CapDecision:
        return await self.record(self.generation_scopes(user_id), usd, now)

    async def record_assistant(
        self,
        usd: object,
        *,
        user_id: object | None = None,
        ip_key: str | None = None,
        now: datetime | None = None,
    ) -> CapDecision:
        return await self.record(self.assistant_scopes(user_id=user_id, ip_key=ip_key), usd, now)

    async def _send(self, level: AlertLevel, status: CapStatus) -> None:
        if self.alerts is None:
            logger.warning("cap alert %s for %s not sent: no alert sink configured", level, status.name)
            return
        payload = {
            "cap": status.name,
            "kind": status.kind,
            "scope_id": status.scope_id,
            "period": status.period,
            "level": level,
            "spend_usd": str(status.spent),
            "cap_usd": str(status.cap),
            "resets_at": status.resets_at.isoformat(),
        }
        try:
            await self.alerts.send_alert(f"cap_{level}", payload)
        except Exception:
            logger.exception("cap alert %s for %s could not be sent", level, status.name)


# --- in-memory backend --------------------------------------------------------------------


class InMemoryCostUsageStore:
    """Thread-safe in-memory ``cost_usage``."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str], UsageRow] = {}
        self._lock = threading.Lock()

    def rows(self) -> list[UsageRow]:
        with self._lock:
            return list(self._rows.values())

    async def get(self, scope: str, scope_id: str, period: str) -> UsageRow:
        with self._lock:
            return self._rows.get((scope, scope_id, period), UsageRow(scope, scope_id, period))

    async def add(self, scope: str, scope_id: str, period: str, usd: Decimal) -> UsageRow:
        key = (_kind(scope), _scope_id(scope_id), period)
        amount = to_usd(usd)
        with self._lock:
            row = self._rows.get(key, UsageRow(*key))
            row = UsageRow(*key, usd=row.usd + amount, alerted_80=row.alerted_80, alerted_100=row.alerted_100)
            self._rows[key] = row
            return row

    async def mark_alerted(self, scope: str, scope_id: str, period: str, level: AlertLevel) -> bool:
        key = (scope, scope_id, period)
        with self._lock:
            row = self._rows.get(key, UsageRow(*key))
            if row.alerted(level):
                return False
            flags = {"alerted_80": True} if level == 80 else {"alerted_100": True}
            self._rows[key] = UsageRow(
                *key,
                usd=row.usd,
                alerted_80=flags.get("alerted_80", row.alerted_80),
                alerted_100=flags.get("alerted_100", row.alerted_100),
            )
            return True


# --- PostgreSQL backend -------------------------------------------------------------------


def _default_sessionmaker() -> Callable[[], Any]:
    from ddi_ai.db.session import get_async_sessionmaker

    return get_async_sessionmaker()


class SqlCostUsageStore:
    """``cost_usage`` on PostgreSQL; every call commits its own short transaction."""

    def __init__(self, sessionmaker: Callable[[], Any] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            self._sessionmaker = _default_sessionmaker()
        return self._sessionmaker

    @staticmethod
    def _table() -> Any:
        from ddi_ai.db.tables import CostUsage

        return CostUsage.__table__

    @staticmethod
    def _row(scope: str, scope_id: str, period: str, r: Any) -> UsageRow:
        return UsageRow(
            scope=scope,
            scope_id=scope_id,
            period=period,
            usd=Decimal(r.usd),
            alerted_80=bool(r.alerted_80),
            alerted_100=bool(r.alerted_100),
        )

    async def get(self, scope: str, scope_id: str, period: str) -> UsageRow:
        from sqlalchemy import select

        t = self._table()
        async with self._maker()() as session:
            r = (
                await session.execute(
                    select(t.c.usd, t.c.alerted_80, t.c.alerted_100).where(
                        t.c.scope == scope, t.c.scope_id == scope_id, t.c.period == period
                    )
                )
            ).one_or_none()
        return UsageRow(scope, scope_id, period) if r is None else self._row(scope, scope_id, period, r)

    async def add(self, scope: str, scope_id: str, period: str, usd: Decimal) -> UsageRow:
        from sqlalchemy import func
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        t = self._table()
        kind, sid, amount = _kind(scope), _scope_id(scope_id), to_usd(usd)
        stmt = pg_insert(t).values(scope=kind, scope_id=sid, period=period, usd=amount)
        stmt = stmt.on_conflict_do_update(
            index_elements=[t.c.scope, t.c.scope_id, t.c.period],
            set_={"usd": t.c.usd + stmt.excluded.usd, "updated_at": func.now()},
        ).returning(t.c.usd, t.c.alerted_80, t.c.alerted_100)
        async with self._maker()() as session, session.begin():
            r = (await session.execute(stmt)).one()
        return self._row(kind, sid, period, r)

    async def mark_alerted(self, scope: str, scope_id: str, period: str, level: AlertLevel) -> bool:
        from sqlalchemy import func, update

        t = self._table()
        column = t.c.alerted_80 if level == 80 else t.c.alerted_100
        stmt = (
            update(t)
            .where(t.c.scope == scope, t.c.scope_id == scope_id, t.c.period == period, column.is_(False))
            .values({column.name: True, "updated_at": func.now()})
            .returning(t.c.scope)
        )
        async with self._maker()() as session, session.begin():
            return (await session.execute(stmt)).one_or_none() is not None
