"""Shared rate limiter (Req 5.9, 6.5, 6.6, 17.7, 27.1; design Property 34).

Two limit shapes, each with a Redis implementation (state shared across API
workers) and an in-memory one (tests, single-process dev) with identical
semantics:

* :meth:`hit` - rolling window: at most ``limit`` allowed hits in any window of
  ``window`` seconds. A hit at ``t`` stops counting at ``t + window`` (a hit
  exactly ``window`` seconds old no longer counts). Rejected hits are not
  recorded, so they never extend a lockout. When rejected, the return value is
  the number of seconds until enough counted hits leave the window for one more
  hit to be allowed (with a constant limit: until the oldest counted hit
  leaves).
* :meth:`hit_daily` - UTC calendar day: at most ``limit`` allowed hits per UTC
  date. When rejected, the return value is the number of seconds until the next
  UTC midnight (Req 27.1/27.3).

Both return ``None`` when the hit is allowed (and counted). The window length is
part of the storage key, so one logical key can carry several limits (e.g.
per-minute and per-hour) without them sharing state; per-day state is separate
again. Mapping a rejection to 429 + ``Retry-After`` (or to 202 for per-address
mail limits, Req 6.6) is the caller's job.

:class:`RedisRateLimiter` raises :class:`RateLimiterUnavailable` when Redis
cannot be reached so callers can fail closed (design: 503 for auth endpoints).

Keys may contain raw IP addresses; Redis keys carry a TTL so that state expires
on its own (retention ``ratelimit_ip``).
"""

from __future__ import annotations

import bisect
import math
import threading
import time
import uuid
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:  # pragma: no cover
    import redis

DEFAULT_KEY_PREFIX = "ddi:rl:"
DEFAULT_SOCKET_TIMEOUT_SECONDS = 2.0
# Daily counters live a little past midnight so a slightly fast worker clock
# never sees an expired key for the day it still considers current.
DAILY_TTL_GRACE_SECONDS = 3600
_US = 1_000_000

Clock = Callable[[], float]

# KEYS[1] sorted set of allowed hits (score = member time in microseconds).
# ARGV: limit, window_us, now_us, unique member.
# Returns -1 when allowed, else microseconds until the next hit is allowed.
_WINDOW_SCRIPT = """
local key = KEYS[1]
local limit = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
local count = redis.call('ZCARD', key)
if count >= limit then
  local idx = count - limit
  local entry = redis.call('ZRANGE', key, idx, idx, 'WITHSCORES')
  local retry = tonumber(entry[2]) + window - now
  if retry < 1 then retry = 1 end
  return retry
end
redis.call('ZADD', key, now, ARGV[4])
redis.call('PEXPIRE', key, math.ceil(window / 1000))
return -1
"""

# KEYS[1] counter for one UTC date. ARGV: limit, expire-at (unix seconds).
# Returns 1 when allowed, 0 when the day's limit is reached.
_DAILY_SCRIPT = """
local count = tonumber(redis.call('GET', KEYS[1]) or '0')
if count >= tonumber(ARGV[1]) then
  return 0
end
redis.call('INCR', KEYS[1])
redis.call('EXPIREAT', KEYS[1], ARGV[2])
return 1
"""


class RateLimiterUnavailable(RuntimeError):
    """The shared rate-limit store could not be reached; callers fail closed."""


class RateLimiter(Protocol):
    """Common interface of :class:`RedisRateLimiter` and :class:`InMemoryRateLimiter`."""

    def hit(self, key: str, limit: int, window: float) -> float | None: ...

    def hit_daily(self, key: str, limit: int) -> float | None: ...


# ================================================================ helpers


def utc_day(now: float) -> date:
    """UTC calendar date of the unix timestamp ``now``."""
    return datetime.fromtimestamp(now, tz=timezone.utc).date()


def next_utc_midnight(now: float) -> datetime:
    """The first UTC midnight strictly after ``now`` (when daily limits reset)."""
    day = utc_day(now) + timedelta(days=1)
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def seconds_until_next_utc_midnight(now: float) -> float:
    return next_utc_midnight(now).timestamp() - now


def _check_limit(limit: int) -> None:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be an integer >= 1")


def _check_window(window: float) -> None:
    numeric = isinstance(window, (int, float)) and not isinstance(window, bool)
    if not numeric or not math.isfinite(window) or window <= 0:
        raise ValueError("window must be a positive number of seconds")


# ================================================================== Redis


class RedisRateLimiter:
    """Rate limiter backed by Redis; each check is one atomic Lua script.

    Uses the synchronous ``redis`` client like the rest of the code base. Pass
    exactly one of ``client`` or ``url``. Timestamps come from ``clock``
    (unix seconds, default :func:`time.time`), so API workers should run with
    synchronised clocks.
    """

    def __init__(
        self,
        client: redis.Redis | None = None,
        *,
        url: str | None = None,
        key_prefix: str = DEFAULT_KEY_PREFIX,
        clock: Clock = time.time,
        socket_timeout: float = DEFAULT_SOCKET_TIMEOUT_SECONDS,
    ) -> None:
        if (client is None) == (url is None):
            raise ValueError("pass exactly one of client or url")
        if not key_prefix:
            raise ValueError("key_prefix must not be empty")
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
        # register_script uses EVALSHA and reloads the script on NOSCRIPT.
        self._window_script: Any = client.register_script(_WINDOW_SCRIPT)
        self._daily_script: Any = client.register_script(_DAILY_SCRIPT)

    def _errors(self) -> tuple[type[BaseException], ...]:
        from redis.exceptions import RedisError

        return (RedisError, OSError)

    def window_key(self, key: str, window: float) -> str:
        return f"{self.key_prefix}win:{round(window * _US)}:{key}"

    def daily_key(self, key: str, day: date) -> str:
        return f"{self.key_prefix}day:{day.isoformat()}:{key}"

    def hit(self, key: str, limit: int, window: float) -> float | None:
        """Record a hit on ``key``; ``None`` if allowed, else seconds until a retry is allowed."""
        _check_limit(limit)
        _check_window(window)
        window_us = max(1, round(window * _US))
        now_us = round(self.clock() * _US)
        try:
            result = self._window_script(
                keys=[self.window_key(key, window)],
                args=[limit, window_us, now_us, uuid.uuid4().hex],
            )
        except self._errors() as exc:
            raise RateLimiterUnavailable(f"rate limiter unavailable ({type(exc).__name__})") from exc
        retry_us = int(result)
        return None if retry_us < 0 else retry_us / _US

    def hit_daily(self, key: str, limit: int) -> float | None:
        """Record a hit for the current UTC day; ``None`` if allowed, else seconds until next UTC midnight."""
        _check_limit(limit)
        now = self.clock()
        expire_at = math.ceil(next_utc_midnight(now).timestamp()) + DAILY_TTL_GRACE_SECONDS
        try:
            allowed = self._daily_script(
                keys=[self.daily_key(key, utc_day(now))],
                args=[limit, expire_at],
            )
        except self._errors() as exc:
            raise RateLimiterUnavailable(f"rate limiter unavailable ({type(exc).__name__})") from exc
        return None if int(allowed) == 1 else seconds_until_next_utc_midnight(now)


# ============================================================== in-memory


class InMemoryRateLimiter:
    """Thread-safe per-process limiter with the same semantics as :class:`RedisRateLimiter`.

    ``clock`` returns unix seconds (default :func:`time.time`); tests inject a
    controllable clock. ``max_keys`` bounds memory: once reached, expired
    windows are pruned before a new key is added.
    """

    def __init__(self, *, clock: Clock = time.time, max_keys: int = 10_000) -> None:
        self.clock = clock
        self.max_keys = max_keys
        self._windows: dict[tuple[str, float], list[float]] = {}
        self._days: dict[tuple[str, date], int] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window: float) -> float | None:
        """Record a hit on ``key``; ``None`` if allowed, else seconds until a retry is allowed."""
        _check_limit(limit)
        _check_window(window)
        now = self.clock()
        with self._lock:
            slot = (key, float(window))
            if slot not in self._windows and len(self._windows) >= self.max_keys:
                self._prune(now)
            hits = self._windows.setdefault(slot, [])
            # Drop hits at or before now - window (same rule as ZREMRANGEBYSCORE).
            del hits[: bisect.bisect_right(hits, now - window)]
            count = len(hits)
            if count >= limit:
                return max(hits[count - limit] + window - now, 0.0)
            bisect.insort(hits, now)
            return None

    def hit_daily(self, key: str, limit: int) -> float | None:
        """Record a hit for the current UTC day; ``None`` if allowed, else seconds until next UTC midnight."""
        _check_limit(limit)
        now = self.clock()
        day = utc_day(now)
        with self._lock:
            for stale in [k for k in self._days if k[1] < day]:
                del self._days[stale]
            slot = (key, day)
            count = self._days.get(slot, 0)
            if count >= limit:
                return seconds_until_next_utc_midnight(now)
            self._days[slot] = count + 1
            return None

    def _prune(self, now: float) -> None:
        for slot in [s for s, hits in self._windows.items() if not hits or hits[-1] <= now - s[1]]:
            del self._windows[slot]

    def reset(self) -> None:
        with self._lock:
            self._windows.clear()
            self._days.clear()


__all__ = [
    "DEFAULT_KEY_PREFIX",
    "InMemoryRateLimiter",
    "RateLimiter",
    "RateLimiterUnavailable",
    "RedisRateLimiter",
    "next_utc_midnight",
    "seconds_until_next_utc_midnight",
    "utc_day",
]
