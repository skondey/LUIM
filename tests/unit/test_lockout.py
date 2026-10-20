"""Unit tests for the sign-in lockout (Req 17.6, 21.9).

Examples run against :class:`InMemoryLockout` with an injected clock; the Redis
variant has the same semantics but needs a real Redis, so only its offline
argument checks are covered here.
"""

from __future__ import annotations

import pytest

from ddi_ai.accounts.lockout import (
    FAILURE_WINDOW_SECONDS,
    LOCK_SECONDS,
    FailureOutcome,
    InMemoryLockout,
    LockoutUnavailable,
    RedisLockout,
)
from ddi_ai.config.loader import load_config
from ddi_ai.security.ratelimit import RateLimiterUnavailable

NOT_LOCKED = FailureOutcome(locked=False, send_notice=False)
NEW_LOCK = FailureOutcome(locked=True, send_notice=True)
STILL_LOCKED = FailureOutcome(locked=True, send_notice=False)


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
def lockout(clock: Clock) -> InMemoryLockout:
    return InMemoryLockout(threshold=3, clock=clock)


def test_locks_at_threshold_with_one_notice(lockout, clock):
    assert lockout.record_failure("u1") == NOT_LOCKED
    assert lockout.record_failure("u1") == NOT_LOCKED
    assert not lockout.is_locked("u1")
    assert lockout.record_failure("u1") == NEW_LOCK
    assert lockout.is_locked("u1")
    assert lockout.lock_remaining("u1") == pytest.approx(LOCK_SECONDS)
    # Further attempts while locked never trigger another notice.
    for _ in range(5):
        clock.advance(60)
        assert lockout.record_failure("u1") == STILL_LOCKED


def test_lock_lasts_fifteen_minutes_and_is_not_extended(lockout, clock):
    start = clock.now
    for _ in range(3):
        lockout.record_failure("u1")
    clock.now = start + LOCK_SECONDS - 1
    lockout.record_failure("u1")  # not counted, does not extend
    assert lockout.lock_remaining("u1") == pytest.approx(1)
    clock.now = start + LOCK_SECONDS
    assert not lockout.is_locked("u1")
    # A fresh threshold of failures is needed after the lock ends.
    assert lockout.record_failure("u1") == NOT_LOCKED
    assert lockout.record_failure("u1") == NOT_LOCKED
    assert lockout.record_failure("u1") == NEW_LOCK


def test_success_does_not_lift_an_active_lock(lockout):
    for _ in range(3):
        lockout.record_failure("u1")
    lockout.record_success("u1")
    assert lockout.is_locked("u1")


def test_failures_older_than_window_do_not_count(lockout, clock):
    start = clock.now
    lockout.record_failure("u1")
    clock.advance(60)
    lockout.record_failure("u1")
    # First failure is exactly 15 minutes old and no longer counts.
    clock.now = start + FAILURE_WINDOW_SECONDS
    assert lockout.record_failure("u1") == NOT_LOCKED
    assert lockout.record_failure("u1") == NEW_LOCK


def test_success_resets_failure_count(lockout):
    lockout.record_failure("u1")
    lockout.record_failure("u1")
    lockout.record_success("u1")
    assert lockout.record_failure("u1") == NOT_LOCKED
    assert lockout.record_failure("u1") == NOT_LOCKED
    assert lockout.record_failure("u1") == NEW_LOCK


def test_accounts_are_independent(lockout):
    for _ in range(3):
        lockout.record_failure("u1")
    assert lockout.is_locked("u1")
    assert not lockout.is_locked("u2")
    assert lockout.record_failure("u2") == NOT_LOCKED


def test_reset_clears_state(lockout):
    for _ in range(3):
        lockout.record_failure("u1")
    lockout.reset()
    assert not lockout.is_locked("u1")


def test_threshold_comes_from_config(clock):
    cfg = load_config("test", env={}, overrides={"auth": {"lockout_threshold": 4}})
    lockout = InMemoryLockout.from_config(cfg, clock=clock)
    assert lockout.threshold == 4
    assert [lockout.record_failure("u1").locked for _ in range(4)] == [False, False, False, True]


@pytest.mark.parametrize("threshold", [0, -1, 2.5, True])
def test_rejects_invalid_threshold(threshold):
    with pytest.raises(ValueError):
        InMemoryLockout(threshold=threshold)


def test_redis_lockout_requires_exactly_one_of_client_or_url():
    with pytest.raises(ValueError):
        RedisLockout()


def test_unavailable_is_a_rate_limiter_unavailable():
    # Lets the existing fail-closed 503 handling cover lockout outages too.
    assert issubclass(LockoutUnavailable, RateLimiterUnavailable)
