"""Sign-in lockout (Req 17.6, 21.9; design "Lockout", Property 35).

Failed sign-in attempts (wrong password or invalid MFA code, and failed
privacy re-authentication per Req 21.9) are counted per account in a rolling
15-minute window. When the count reaches ``auth.lockout_threshold`` the
account is locked for 15 minutes:

* Redis keys: sorted set ``fail:{user_id}`` (one member per failure, score =
  time in microseconds) and ``lock:{user_id}`` with a 15-minute TTL.
* The lock is created with ``SET NX``; only the attempt that creates it gets
  ``send_notice=True``, so at most one lockout notice is sent per lock even
  with concurrent API workers.
* While locked, :meth:`record_failure` does not count the attempt (it cannot
  extend the lock) and callers refuse every sign-in, including correct
  credentials, with the generic failure message after the same argon2 work.
* :meth:`record_success` clears the failure count. It never lifts a lock;
  callers check :meth:`is_locked` before accepting credentials.
* A failure exactly 15 minutes old no longer counts, and a lock ends exactly
  15 minutes after it was set (same boundary rules as
  :mod:`ddi_ai.security.ratelimit`). The failure set is cleared when a lock is
  set, so a fresh threshold of failures is needed after the lock ends.

:class:`RedisLockout` raises :class:`LockoutUnavailable` when Redis cannot be
reached so callers can fail closed (503). :class:`InMemoryLockout` has the same
semantics for tests and single-process dev, with an injectable clock.
"""

from __future__ import annotations

import bisect
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from ddi_ai.compat.legacy_names import AUTH_KEY_PREFIX
from ddi_ai.security.ratelimit import RateLimiterUnavailable

if TYPE_CHECKING:  # pragma: no cover
    import redis

    from ddi_ai.config.schema import AppConfig

DEFAULT_KEY_PREFIX = AUTH_KEY_PREFIX
DEFAULT_SOCKET_TIMEOUT_SECONDS = 2.0
DEFAULT_THRESHOLD = 5
FAILURE_WINDOW_SECONDS = 15 * 60
LOCK_SECONDS = 15 * 60
_US = 1_000_000

Clock = Callable[[], float]

# KEYS[1] failure sorted set, KEYS[2] lock key.
# ARGV: threshold, window_us, now_us, unique member, lock_ms.
# Returns {locked, notice}: {1, 0} already locked (attempt not counted),
# {1, 1} this failure created the lock, {0, 0} counted, not locked.
_FAILURE_SCRIPT = """
if redis.call('EXISTS', KEYS[2]) == 1 then
  return {1, 0}
end
local now = tonumber(ARGV[3])
local window = tonumber(ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
redis.call('ZADD', KEYS[1], now, ARGV[4])
redis.call('PEXPIRE', KEYS[1], math.ceil(window / 1000))
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then
  local created = redis.call('SET', KEYS[2], ARGV[3], 'NX', 'PX', ARGV[5])
  redis.call('DEL', KEYS[1])
  if created then
    return {1, 1}
  end
  return {1, 0}
end
return {0, 0}
"""


class LockoutUnavailable(RateLimiterUnavailable):
    """The lockout store could not be reached; callers fail closed."""


@dataclass(frozen=True)
class FailureOutcome:
    """Result of :meth:`Lockout.record_failure`.

    ``locked``: the account is locked after this attempt.
    ``send_notice``: this attempt created the lock; send the one lockout notice.
    """

    locked: bool
    send_notice: bool


class Lockout(Protocol):
    """Common interface of :class:`RedisLockout` and :class:`InMemoryLockout`."""

    threshold: int

    def lock_remaining(self, user_id: object) -> float | None: ...

    def is_locked(self, user_id: object) -> bool: ...

    def record_failure(self, user_id: object) -> FailureOutcome: ...

    def record_success(self, user_id: object) -> None: ...


def _check_threshold(threshold: int) -> int:
    if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold < 1:
        raise ValueError("threshold must be an integer >= 1")
    return threshold


def threshold_from_config(config: AppConfig) -> int:
    """``auth.lockout_threshold`` (3..20, default 5; bounds enforced by the schema)."""
    return int(config.auth.lockout_threshold)


# ================================================================== Redis


class RedisLockout:
    """Lockout state in Redis, shared across API workers (sync ``redis`` client).

    Pass exactly one of ``client`` or ``url``. Timestamps come from ``clock``
    (unix seconds); the lock itself expires through its Redis TTL.
    """

    def __init__(
        self,
        client: redis.Redis | None = None,
        *,
        url: str | None = None,
        threshold: int = DEFAULT_THRESHOLD,
        key_prefix: str = DEFAULT_KEY_PREFIX,
        clock: Clock = time.time,
        socket_timeout: float = DEFAULT_SOCKET_TIMEOUT_SECONDS,
    ) -> None:
        if (client is None) == (url is None):
            raise ValueError("pass exactly one of client or url")
        if not key_prefix:
            raise ValueError("key_prefix must not be empty")
        self.threshold = _check_threshold(threshold)
        if client is None:
            import redis as redis_lib

            client = redis_lib.Redis.from_url(
                url,
                socket_timeout=socket_timeout,
                socket_connect_timeout=socket_timeout,
            )
        self.client = client
        self.key_prefix = key_prefix
        self.clock = clock
        self._failure_script: Any = client.register_script(_FAILURE_SCRIPT)

    @classmethod
    def from_config(cls, config: AppConfig, client: redis.Redis, **kwargs: Any) -> RedisLockout:
        return cls(client, threshold=threshold_from_config(config), **kwargs)

    def _errors(self) -> tuple[type[BaseException], ...]:
        from redis.exceptions import RedisError

        return (RedisError, OSError)

    def fail_key(self, user_id: object) -> str:
        return f"{self.key_prefix}fail:{user_id}"

    def lock_key(self, user_id: object) -> str:
        return f"{self.key_prefix}lock:{user_id}"

    def lock_remaining(self, user_id: object) -> float | None:
        """Seconds left on the account's lock, or ``None`` when not locked."""
        try:
            pttl = int(self.client.pttl(self.lock_key(user_id)))
        except self._errors() as exc:
            raise LockoutUnavailable(f"lockout store unavailable ({type(exc).__name__})") from exc
        # -2: no key, -1: no TTL (never set by this module; treat as unlocked).
        return pttl / 1000 if pttl > 0 else None

    def is_locked(self, user_id: object) -> bool:
        return self.lock_remaining(user_id) is not None

    def record_failure(self, user_id: object) -> FailureOutcome:
        """Count one failed attempt; lock the account when the threshold is reached."""
        now_us = round(self.clock() * _US)
        try:
            locked, notice = self._failure_script(
                keys=[self.fail_key(user_id), self.lock_key(user_id)],
                args=[
                    self.threshold,
                    FAILURE_WINDOW_SECONDS * _US,
                    now_us,
                    uuid.uuid4().hex,
                    LOCK_SECONDS * 1000,
                ],
            )
        except self._errors() as exc:
            raise LockoutUnavailable(f"lockout store unavailable ({type(exc).__name__})") from exc
        return FailureOutcome(locked=int(locked) == 1, send_notice=int(notice) == 1)

    def record_success(self, user_id: object) -> None:
        """Reset the failed-attempt count after a successful sign-in."""
        try:
            self.client.delete(self.fail_key(user_id))
        except self._errors() as exc:
            raise LockoutUnavailable(f"lockout store unavailable ({type(exc).__name__})") from exc


# ============================================================== in-memory


class InMemoryLockout:
    """Thread-safe per-process lockout with the same semantics as :class:`RedisLockout`."""

    def __init__(self, *, threshold: int = DEFAULT_THRESHOLD, clock: Clock = time.time) -> None:
        self.threshold = _check_threshold(threshold)
        self.clock = clock
        self._failures: dict[str, list[float]] = {}
        self._locks: dict[str, float] = {}  # user -> lock expiry (unix seconds)
        self._lock = threading.Lock()

    @classmethod
    def from_config(cls, config: AppConfig, **kwargs: Any) -> InMemoryLockout:
        return cls(threshold=threshold_from_config(config), **kwargs)

    def _active_lock(self, user: str, now: float) -> float | None:
        expiry = self._locks.get(user)
        if expiry is None:
            return None
        if now >= expiry:
            del self._locks[user]
            return None
        return expiry - now

    def lock_remaining(self, user_id: object) -> float | None:
        """Seconds left on the account's lock, or ``None`` when not locked."""
        with self._lock:
            return self._active_lock(str(user_id), self.clock())

    def is_locked(self, user_id: object) -> bool:
        return self.lock_remaining(user_id) is not None

    def record_failure(self, user_id: object) -> FailureOutcome:
        """Count one failed attempt; lock the account when the threshold is reached."""
        user = str(user_id)
        now = self.clock()
        with self._lock:
            if self._active_lock(user, now) is not None:
                return FailureOutcome(locked=True, send_notice=False)
            failures = self._failures.setdefault(user, [])
            # Drop failures at or before now - window (same rule as ZREMRANGEBYSCORE).
            del failures[: bisect.bisect_right(failures, now - FAILURE_WINDOW_SECONDS)]
            bisect.insort(failures, now)
            if len(failures) >= self.threshold:
                self._locks[user] = now + LOCK_SECONDS
                del self._failures[user]
                return FailureOutcome(locked=True, send_notice=True)
            return FailureOutcome(locked=False, send_notice=False)

    def record_success(self, user_id: object) -> None:
        """Reset the failed-attempt count after a successful sign-in."""
        with self._lock:
            self._failures.pop(str(user_id), None)

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()
            self._locks.clear()


__all__ = [
    "DEFAULT_KEY_PREFIX",
    "DEFAULT_THRESHOLD",
    "FAILURE_WINDOW_SECONDS",
    "LOCK_SECONDS",
    "FailureOutcome",
    "InMemoryLockout",
    "Lockout",
    "LockoutUnavailable",
    "RedisLockout",
    "threshold_from_config",
]
