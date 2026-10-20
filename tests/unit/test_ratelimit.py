"""Unit tests for the shared rate limiter (Req 5.9, 6.5, 17.7, 27.1).

Examples run against :class:`InMemoryRateLimiter` with an injected clock; the
Redis variant has the same semantics but needs a real Redis (no fake is a dev
dependency), so only its offline argument checks are covered here.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from ddi_ai.security.ratelimit import (
    InMemoryRateLimiter,
    RedisRateLimiter,
    next_utc_midnight,
    seconds_until_next_utc_midnight,
)

# 2025-01-01T23:59:00Z
NEAR_MIDNIGHT = datetime(2025, 1, 1, 23, 59, tzinfo=timezone.utc).timestamp()


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def limiter(clock: Clock) -> InMemoryRateLimiter:
    return InMemoryRateLimiter(clock=clock)


# --------------------------------------------------------- rolling window


def test_allows_up_to_limit_then_returns_time_until_oldest_leaves(limiter, clock):
    assert limiter.hit("ip:1", 3, 60) is None
    clock.advance(10)
    assert limiter.hit("ip:1", 3, 60) is None
    clock.advance(10)
    assert limiter.hit("ip:1", 3, 60) is None
    clock.advance(5)
    # Oldest hit at t0 leaves at t0 + 60; now is t0 + 25.
    assert limiter.hit("ip:1", 3, 60) == pytest.approx(35)


def test_hit_exactly_window_old_no_longer_counts(limiter, clock):
    start = clock.now
    assert limiter.hit("k", 1, 60) is None
    clock.now = start + 59.5
    assert limiter.hit("k", 1, 60) == pytest.approx(0.5)
    clock.now = start + 60
    assert limiter.hit("k", 1, 60) is None


def test_rejected_hits_are_not_counted(limiter, clock):
    for _ in range(2):
        assert limiter.hit("k", 2, 60) is None
    for _ in range(5):
        clock.advance(10)
        assert limiter.hit("k", 2, 60) is not None
    clock.advance(10)  # both allowed hits are now 60 s old
    assert limiter.hit("k", 2, 60) is None
    assert limiter.hit("k", 2, 60) is None
    assert limiter.hit("k", 2, 60) is not None


def test_keys_and_windows_are_independent(limiter):
    assert limiter.hit("a", 1, 60) is None
    assert limiter.hit("a", 1, 60) is not None
    assert limiter.hit("b", 1, 60) is None
    # Same key with another window length keeps separate state.
    assert limiter.hit("a", 1, 3600) is None


def test_lowered_limit_waits_until_enough_hits_leave(limiter, clock):
    for _ in range(3):
        assert limiter.hit("k", 3, 60) is None
        clock.advance(10)
    # Hits at 0, 10, 20; now 30. With limit 2, two hits must leave: the one at 10 leaves at 70.
    assert limiter.hit("k", 2, 60) == pytest.approx(40)


def test_reset_clears_state(limiter):
    assert limiter.hit("k", 1, 60) is None
    limiter.hit_daily("k", 1)
    limiter.reset()
    assert limiter.hit("k", 1, 60) is None
    assert limiter.hit_daily("k", 1) is None


# -------------------------------------------------------------- daily limit


def test_daily_limit_resets_at_next_utc_midnight():
    clock = Clock(NEAR_MIDNIGHT)
    limiter = InMemoryRateLimiter(clock=clock)
    assert limiter.hit_daily("user:1", 2) is None
    assert limiter.hit_daily("user:1", 2) is None
    assert limiter.hit_daily("user:1", 2) == pytest.approx(60)
    assert limiter.hit_daily("user:2", 2) is None
    clock.advance(60)  # 2025-01-02T00:00:00Z
    assert limiter.hit_daily("user:1", 2) is None


def test_next_utc_midnight():
    assert next_utc_midnight(NEAR_MIDNIGHT) == datetime(2025, 1, 2, tzinfo=timezone.utc)
    midnight = datetime(2025, 1, 2, tzinfo=timezone.utc).timestamp()
    # Exactly at midnight the next reset is a full day away.
    assert seconds_until_next_utc_midnight(midnight) == pytest.approx(86_400)


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize("limit", [0, -1, 1.5, True])
def test_rejects_invalid_limit(limiter, limit):
    with pytest.raises(ValueError):
        limiter.hit("k", limit, 60)
    with pytest.raises(ValueError):
        limiter.hit_daily("k", limit)


@pytest.mark.parametrize("window", [0, -5, float("inf"), float("nan")])
def test_rejects_invalid_window(limiter, window):
    with pytest.raises(ValueError):
        limiter.hit("k", 1, window)


def test_redis_limiter_requires_exactly_one_of_client_or_url():
    with pytest.raises(ValueError):
        RedisRateLimiter()
