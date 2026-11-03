"""Security anomaly detection (Req 18.3, 23.1; design Property 70).

Anomaly types
    ============================  ===========================================  ========  =========
    type                          threshold (alert when count > value)         window    counted
    ============================  ===========================================  ========  =========
    ``failed_signins_platform``   ``alerts.failed_signins_platform_5m`` (50)   5 min     platform
    ``failed_signins_account``    ``alerts.failed_signins_account_5m`` (10)    5 min     per user id
    ``data_exports_platform``     ``alerts.exports_platform_1h`` (5)           1 h       platform
    ``webhook_signature_failures`` ``alerts.webhook_sig_failures_15m`` (10)    15 min    platform
    ``refresh_token_reuse``       every occurrence (Req 18.3)                  -         -
    ============================  ===========================================  ========  =========

Counting (hot path)
    The ``record_*`` methods add one timestamped event to a counter. Counting is
    a sliding window: at evaluation time ``t`` the observed count is the number
    of events with timestamp in ``(t - window, t]`` (later timestamps from a
    skewed clock are counted too). A failed sign-in counts towards the platform
    counter and, when the account is known, towards that user id's counter.
    Refresh-token reuse is not counted: each occurrence is queued and alerted.
    Recording never raises: a store failure is logged and the event dropped, so
    sign-in, refresh and webhook handling are never broken by the detector.

Evaluation (beat job, every minute: :mod:`ddi_ai.workers.security`)
    :meth:`AnomalyDetector.evaluate` returns the anomalies to alert on now:

    * a counted type is raised iff its observed count exceeds the threshold
      (for ``failed_signins_account``: any account's count does; the alert lists
      every offending user id with its count, at most :data:`MAX_ACCOUNTS_IN_ALERT`);
    * dedupe: a raised type is claimed for one window length (Redis ``SET NX PX``),
      so each type raises at most one alert per window;
    * every queued refresh-token reuse occurrence is raised once.

Payloads (:meth:`Anomaly.payload`) state the type, observed count, threshold,
window and UTC detection time, and identify users by user id only. Subjects
are validated: anything that looks like an email address is refused.

Backends
    :class:`RedisAnomalyStore` (shared by API and worker processes) and
    :class:`InMemoryAnomalyStore` (tests, single-process development) implement
    :class:`AnomalyStore`. Redis keys (prefix ``ddi:anom:``) carry TTLs.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:  # pragma: no cover
    import redis

    from ddi_ai.config.schema import AlertsSection, AppConfig

__all__ = [
    "ANOMALY_KINDS",
    "COUNTED_KINDS",
    "DATA_EXPORTS_PLATFORM",
    "DEFAULT_KEY_PREFIX",
    "FAILED_SIGNINS_ACCOUNT",
    "FAILED_SIGNINS_PLATFORM",
    "MAX_ACCOUNTS_IN_ALERT",
    "PLATFORM_SUBJECT",
    "REFRESH_TOKEN_REUSE",
    "WEBHOOK_SIGNATURE_FAILURES",
    "Anomaly",
    "AnomalyDetector",
    "AnomalyRule",
    "AnomalyStore",
    "AnomalyStoreUnavailable",
    "InMemoryAnomalyStore",
    "RedisAnomalyStore",
    "rules_from_config",
    "valid_subject",
]

logger = logging.getLogger(__name__)

FAILED_SIGNINS_PLATFORM = "failed_signins_platform"
FAILED_SIGNINS_ACCOUNT = "failed_signins_account"
DATA_EXPORTS_PLATFORM = "data_exports_platform"
WEBHOOK_SIGNATURE_FAILURES = "webhook_signature_failures"
REFRESH_TOKEN_REUSE = "refresh_token_reuse"

COUNTED_KINDS: tuple[str, ...] = (
    FAILED_SIGNINS_PLATFORM,
    FAILED_SIGNINS_ACCOUNT,
    DATA_EXPORTS_PLATFORM,
    WEBHOOK_SIGNATURE_FAILURES,
)
ANOMALY_KINDS: tuple[str, ...] = (*COUNTED_KINDS, REFRESH_TOKEN_REUSE)

PLATFORM_SUBJECT = "platform"
MAX_ACCOUNTS_IN_ALERT = 50
MAX_OCCURRENCES_PER_TICK = 100
DEFAULT_KEY_PREFIX = "ddi:anom:"
OCCURRENCE_QUEUE_TTL_S = 24 * 3600

# User ids are UUIDs or short opaque ids; '@' is refused so an email is never a subject.
_SUBJECT_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")


class AnomalyStoreUnavailable(RuntimeError):
    """The counter store could not be reached."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _ts(at: datetime) -> float:
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware datetimes")
    return at.timestamp()


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def valid_subject(value: object) -> str:
    """A counter subject (``platform`` or a user id); raises ``ValueError`` otherwise."""
    text = str(value) if value is not None else ""
    if not _SUBJECT_RE.match(text):
        raise ValueError("anomaly subject must be a user id (1-64 of A-Z a-z 0-9 _ . : -)")
    return text


def _window_text(window_s: int) -> str:
    if window_s % 3600 == 0:
        hours = window_s // 3600
        return f"{hours} h"
    if window_s % 60 == 0:
        return f"{window_s // 60} min"
    return f"{window_s} s"


# --- rules ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class AnomalyRule:
    """One counted anomaly type: alert when the count in ``window_s`` exceeds ``threshold``."""

    kind: str
    threshold: int
    window_s: int
    config_key: str
    per_account: bool = False

    def __post_init__(self) -> None:
        if self.kind not in COUNTED_KINDS:
            raise ValueError(f"unknown counted anomaly type {self.kind!r}")
        if isinstance(self.threshold, bool) or not isinstance(self.threshold, int) or self.threshold < 0:
            raise ValueError("threshold must be a non-negative integer")
        if isinstance(self.window_s, bool) or not isinstance(self.window_s, int) or self.window_s <= 0:
            raise ValueError("window_s must be a positive integer")


def rules_from_config(alerts: AlertsSection | None = None) -> dict[str, AnomalyRule]:
    """The four counted rules with thresholds from ``alerts.*`` (defaults when ``alerts`` is None)."""
    if alerts is None:
        from ddi_ai.config.schema import AlertsSection

        alerts = AlertsSection()
    rules = (
        AnomalyRule(
            FAILED_SIGNINS_PLATFORM, alerts.failed_signins_platform_5m, 300, "alerts.failed_signins_platform_5m"
        ),
        AnomalyRule(
            FAILED_SIGNINS_ACCOUNT,
            alerts.failed_signins_account_5m,
            300,
            "alerts.failed_signins_account_5m",
            per_account=True,
        ),
        AnomalyRule(DATA_EXPORTS_PLATFORM, alerts.exports_platform_1h, 3600, "alerts.exports_platform_1h"),
        AnomalyRule(
            WEBHOOK_SIGNATURE_FAILURES, alerts.webhook_sig_failures_15m, 900, "alerts.webhook_sig_failures_15m"
        ),
    )
    return {rule.kind: rule for rule in rules}


# --- anomalies -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Anomaly:
    """A detected anomaly; :meth:`payload` is the PII-free alert body."""

    kind: str
    observed_count: int
    threshold: int
    window_s: int | None
    detected_at: datetime
    accounts: tuple[tuple[str, int], ...] = ()  # (user id, count) for per-account types
    extra: Mapping[str, Any] = field(default_factory=dict)  # ids and counts only

    @property
    def user_ids(self) -> tuple[str, ...]:
        return tuple(user_id for user_id, _ in self.accounts)

    def payload(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "anomaly": self.kind,
            "observed_count": self.observed_count,
            "threshold": self.threshold,
            "window_s": self.window_s,
            "window": "every occurrence" if self.window_s is None else _window_text(self.window_s),
            "detected_at": _iso(self.detected_at),
        }
        if self.accounts:
            body["user_ids"] = list(self.user_ids)
            body["accounts"] = [{"user_id": uid, "count": n} for uid, n in self.accounts]
        body.update(self.extra)
        return body


# --- ports ---------------------------------------------------------------------------------


class AnomalyStore(Protocol):
    """Counters, dedupe claims and occurrence queues; timestamps are unix seconds."""

    def add(self, counter: str, subject: str, at: float, keep_s: float) -> None:
        """Record one event; it must stay countable for at least ``keep_s``."""
        ...

    def count(self, counter: str, subject: str, at: float, window_s: float) -> int:
        """Events with timestamp > ``at - window_s``; may prune older ones."""
        ...

    def subjects(self, counter: str) -> list[str]: ...

    def forget(self, counter: str, subject: str) -> None: ...

    def claim(self, name: str, at: float, ttl_s: float) -> bool:
        """``True`` for exactly one caller until ``ttl_s`` has passed (SET NX PX)."""
        ...

    def push(self, queue: str, item: Mapping[str, Any]) -> None: ...

    def pop(self, queue: str, limit: int) -> list[dict[str, Any]]: ...


# --- detector ------------------------------------------------------------------------------


class AnomalyDetector:
    """Records security events and evaluates the anomaly rules."""

    def __init__(
        self,
        store: AnomalyStore,
        rules: Mapping[str, AnomalyRule] | None = None,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.store = store
        self.rules = dict(rules) if rules is not None else rules_from_config()
        self.clock = clock

    @classmethod
    def from_config(cls, config: AppConfig, store: AnomalyStore, **kwargs: Any) -> AnomalyDetector:
        return cls(store, rules_from_config(config.alerts), **kwargs)

    # Recording (never raises)

    def _add(self, kind: str, subject: str, at: datetime | None) -> None:
        rule = self.rules.get(kind)
        if rule is None:
            return
        try:
            self.store.add(kind, subject, _ts(at or self.clock()), float(rule.window_s))
        except Exception as exc:  # noqa: BLE001 - counting must not break the caller
            logger.warning("anomaly counter %s not recorded (%s)", kind, type(exc).__name__)

    def record_failed_signin(self, user_id: object | None = None, *, at: datetime | None = None) -> None:
        """One failed sign-in; ``user_id`` when the account exists (never the submitted email)."""
        self._add(FAILED_SIGNINS_PLATFORM, PLATFORM_SUBJECT, at)
        if user_id is None:
            return
        try:
            subject = valid_subject(user_id)
        except ValueError:
            logger.error("failed sign-in not counted per account: subject is not a user id")
            return
        self._add(FAILED_SIGNINS_ACCOUNT, subject, at)

    def record_data_export(self, *, at: datetime | None = None) -> None:
        self._add(DATA_EXPORTS_PLATFORM, PLATFORM_SUBJECT, at)

    def record_webhook_signature_failure(self, *, at: datetime | None = None) -> None:
        self._add(WEBHOOK_SIGNATURE_FAILURES, PLATFORM_SUBJECT, at)

    def record_refresh_reuse(self, event: Any) -> None:
        """Queue one reuse occurrence (``RefreshReuseDetected`` or a mapping with the same fields)."""
        get = event.get if isinstance(event, Mapping) else lambda name, default=None: getattr(event, name, default)
        try:
            user_id = valid_subject(get("user_id"))
            detected = get("detected_at") or self.clock()
            item: dict[str, Any] = {"user_id": user_id, "detected_at": _ts(detected)}
            family = get("family_id")
            if family is not None:
                item["family_id"] = valid_subject(family)
            revoked = get("revoked_session_ids")
            if revoked is not None:
                item["revoked_sessions"] = len(tuple(revoked))
            self.store.push(REFRESH_TOKEN_REUSE, item)
        except Exception as exc:  # noqa: BLE001 - the revocation already happened; never undo it
            logger.error("refresh-token reuse occurrence not queued (%s)", type(exc).__name__)

    # ``SessionManager(on_reuse=detector.on_reuse)``
    on_reuse = record_refresh_reuse

    # Evaluation

    def evaluate(self, now: datetime | None = None) -> list[Anomaly]:
        """Anomalies to alert on now (claims dedupe; see the module docstring)."""
        at_dt = now or self.clock()
        at = _ts(at_dt)
        found: list[Anomaly] = []
        for rule in self.rules.values():
            try:
                anomaly = self._evaluate_rule(rule, at, at_dt)
            except Exception as exc:  # noqa: BLE001 - one broken rule must not hide the others
                logger.error("anomaly rule %s not evaluated (%s)", rule.kind, type(exc).__name__)
                continue
            if anomaly is not None:
                found.append(anomaly)
        found.extend(self._reuse_occurrences())
        return found

    def _evaluate_rule(self, rule: AnomalyRule, at: float, at_dt: datetime) -> Anomaly | None:
        window = float(rule.window_s)
        if not rule.per_account:
            observed = self.store.count(rule.kind, PLATFORM_SUBJECT, at, window)
            if observed <= rule.threshold or not self.store.claim(f"alert:{rule.kind}", at, window):
                return None
            return Anomaly(rule.kind, observed, rule.threshold, rule.window_s, at_dt)
        offenders: list[tuple[str, int]] = []
        for subject in self.store.subjects(rule.kind):
            n = self.store.count(rule.kind, subject, at, window)
            if n == 0:
                self.store.forget(rule.kind, subject)
            elif n > rule.threshold:
                offenders.append((subject, n))
        if not offenders or not self.store.claim(f"alert:{rule.kind}", at, window):
            return None
        offenders.sort(key=lambda item: (-item[1], item[0]))
        listed = tuple(offenders[:MAX_ACCOUNTS_IN_ALERT])
        extra = {"accounts_over_threshold": len(offenders)}
        return Anomaly(rule.kind, listed[0][1], rule.threshold, rule.window_s, at_dt, accounts=listed, extra=extra)

    def _reuse_occurrences(self) -> list[Anomaly]:
        try:
            items = self.store.pop(REFRESH_TOKEN_REUSE, MAX_OCCURRENCES_PER_TICK)
        except Exception as exc:  # noqa: BLE001
            logger.error("refresh-token reuse queue not read (%s)", type(exc).__name__)
            return []
        out: list[Anomaly] = []
        for item in items:
            try:
                user_id = valid_subject(item["user_id"])
                detected = datetime.fromtimestamp(float(item["detected_at"]), tz=UTC)
                extra: dict[str, Any] = {}
                if "family_id" in item:
                    extra["family_id"] = valid_subject(item["family_id"])
                if "revoked_sessions" in item:
                    extra["revoked_sessions"] = int(item["revoked_sessions"])
            except (KeyError, TypeError, ValueError):
                logger.error("malformed refresh-token reuse occurrence dropped")
                continue
            out.append(Anomaly(REFRESH_TOKEN_REUSE, 1, 0, None, detected, accounts=((user_id, 1),), extra=extra))
        return out


# --- in-memory backend ---------------------------------------------------------------------


class InMemoryAnomalyStore:
    """Thread-safe per-process :class:`AnomalyStore` with the Redis semantics."""

    def __init__(self) -> None:
        self._events: dict[tuple[str, str], list[float]] = {}
        self._subjects: dict[str, set[str]] = {}
        self._claims: dict[str, float] = {}
        self._queues: dict[str, deque[dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self.unavailable = False  # simulate an outage

    def _check(self) -> None:
        if self.unavailable:
            raise AnomalyStoreUnavailable("anomaly store unavailable")

    def add(self, counter: str, subject: str, at: float, keep_s: float) -> None:
        with self._lock:
            self._check()
            self._events.setdefault((counter, subject), []).append(at)
            self._subjects.setdefault(counter, set()).add(subject)

    def count(self, counter: str, subject: str, at: float, window_s: float) -> int:
        cutoff = at - window_s
        with self._lock:
            self._check()
            events = [ts for ts in self._events.get((counter, subject), []) if ts > cutoff]
            if events:
                self._events[(counter, subject)] = events
            else:
                self._events.pop((counter, subject), None)
            return len(events)

    def subjects(self, counter: str) -> list[str]:
        with self._lock:
            self._check()
            return sorted(self._subjects.get(counter, set()))

    def forget(self, counter: str, subject: str) -> None:
        with self._lock:
            self._check()
            self._subjects.get(counter, set()).discard(subject)

    def claim(self, name: str, at: float, ttl_s: float) -> bool:
        with self._lock:
            self._check()
            expires = self._claims.get(name)
            if expires is not None and at < expires:
                return False
            self._claims[name] = at + ttl_s
            return True

    def push(self, queue: str, item: Mapping[str, Any]) -> None:
        payload = json.loads(json.dumps(dict(item)))  # same JSON round trip as Redis
        with self._lock:
            self._check()
            self._queues.setdefault(queue, deque()).append(payload)

    def pop(self, queue: str, limit: int) -> list[dict[str, Any]]:
        with self._lock:
            self._check()
            q = self._queues.get(queue)
            out: list[dict[str, Any]] = []
            while q and len(out) < limit:
                out.append(q.popleft())
            return out


# --- Redis backend ------------------------------------------------------------------------


class RedisAnomalyStore:
    """:class:`AnomalyStore` on Redis (synchronous client, like the rate limiter).

    Keys: ``c:{counter}:{subject}`` sorted set of event timestamps, ``s:{counter}``
    set of subjects, ``d:{name}`` dedupe claim, ``q:{queue}`` list of JSON items.
    Errors raise :class:`AnomalyStoreUnavailable`.
    """

    def __init__(
        self,
        client: redis.Redis | None = None,
        *,
        url: str | None = None,
        key_prefix: str = DEFAULT_KEY_PREFIX,
        socket_timeout: float = 2.0,
    ) -> None:
        if (client is None) == (url is None):
            raise ValueError("pass exactly one of client or url")
        if not key_prefix:
            raise ValueError("key_prefix must not be empty")
        if client is None:
            import redis as redis_lib

            client = redis_lib.Redis.from_url(
                url, socket_timeout=socket_timeout, socket_connect_timeout=socket_timeout
            )
        self.client = client
        self.prefix = key_prefix

    def _errors(self) -> tuple[type[BaseException], ...]:
        from redis.exceptions import RedisError

        return (RedisError, OSError)

    def _call(self, fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except self._errors() as exc:
            raise AnomalyStoreUnavailable(f"anomaly store unavailable ({type(exc).__name__})") from exc

    def _counter_key(self, counter: str, subject: str) -> str:
        return f"{self.prefix}c:{counter}:{subject}"

    def add(self, counter: str, subject: str, at: float, keep_s: float) -> None:
        key = self._counter_key(counter, subject)
        member = f"{at:.6f}:{secrets.token_hex(4)}"
        ttl_ms = int((keep_s + 60) * 1000)

        def run() -> None:
            pipe = self.client.pipeline(transaction=True)
            pipe.zadd(key, {member: at})
            pipe.pexpire(key, ttl_ms)
            pipe.sadd(f"{self.prefix}s:{counter}", subject)
            pipe.pexpire(f"{self.prefix}s:{counter}", ttl_ms)
            pipe.execute()

        self._call(run)

    def count(self, counter: str, subject: str, at: float, window_s: float) -> int:
        key = self._counter_key(counter, subject)
        cutoff = at - window_s

        def run() -> int:
            pipe = self.client.pipeline(transaction=True)
            pipe.zremrangebyscore(key, "-inf", cutoff)
            pipe.zcount(key, f"({cutoff}", "+inf")
            return int(pipe.execute()[1])

        return self._call(run)

    def subjects(self, counter: str) -> list[str]:
        raw = self._call(lambda: self.client.smembers(f"{self.prefix}s:{counter}"))
        return sorted(m.decode() if isinstance(m, bytes) else str(m) for m in raw)

    def forget(self, counter: str, subject: str) -> None:
        self._call(lambda: self.client.srem(f"{self.prefix}s:{counter}", subject))

    def claim(self, name: str, at: float, ttl_s: float) -> bool:
        ttl_ms = max(int(ttl_s * 1000), 1)
        return bool(self._call(lambda: self.client.set(f"{self.prefix}d:{name}", "1", nx=True, px=ttl_ms)))

    def push(self, queue: str, item: Mapping[str, Any]) -> None:
        key = f"{self.prefix}q:{queue}"
        data = json.dumps(dict(item), sort_keys=True)

        def run() -> None:
            pipe = self.client.pipeline(transaction=True)
            pipe.rpush(key, data)
            pipe.expire(key, OCCURRENCE_QUEUE_TTL_S)
            pipe.execute()

        self._call(run)

    def pop(self, queue: str, limit: int) -> list[dict[str, Any]]:
        key = f"{self.prefix}q:{queue}"
        raw = self._call(lambda: self.client.lpop(key, limit)) or []
        out: list[dict[str, Any]] = []
        for entry in raw:
            try:
                value = json.loads(entry)
            except (TypeError, ValueError):
                logger.error("malformed anomaly queue entry dropped")
                continue
            if isinstance(value, dict):
                out.append(value)
        return out
