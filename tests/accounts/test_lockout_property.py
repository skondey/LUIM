"""Property 35: Lockout (task 7.12).

Runs random sequences of sign-in attempts (wrong / correct credentials), direct
failure / success records and clock advances for two users against
:class:`InMemoryLockout` with an injected clock (no Redis, no database), and
compares every outcome with a simple model:

* a failure counts only while the account is unlocked; failures at or before
  ``now - 15 min`` no longer count;
* when the counted failures reach the threshold the account is locked for
  15 minutes (``now < locked_at + 15 min``) and the counter is cleared;
* only the failure that creates the lock gets ``send_notice=True`` (one notice
  per lock);
* a success clears the counter but never lifts a lock;
* while locked every sign-in is refused, including correct credentials.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.accounts.lockout import (
    FAILURE_WINDOW_SECONDS,
    LOCK_SECONDS,
    FailureOutcome,
    InMemoryLockout,
)

USERS = ("user-a", "user-b")
START = 1_700_000_000.0  # integer-valued float: sums of the advances below stay exact

# --- strategies ---------------------------------------------------------------------------

advances = st.one_of(
    st.integers(min_value=0, max_value=20 * 60).map(float),
    # Land on and around the window / lock boundaries.
    st.sampled_from(
        [
            0.5,
            float(FAILURE_WINDOW_SECONDS - 1),
            float(FAILURE_WINDOW_SECONDS),
            float(FAILURE_WINDOW_SECONDS + 1),
            float(LOCK_SECONDS - 1),
            float(LOCK_SECONDS),
        ]
    ),
)

user_idx = st.integers(0, len(USERS) - 1)

operations = st.lists(
    st.one_of(
        # Weight failures so that thresholds are actually reached.
        st.tuples(st.just("fail"), user_idx),
        st.tuples(st.just("fail"), user_idx),
        st.tuples(st.just("fail"), user_idx),
        st.tuples(st.just("success"), user_idx),
        st.tuples(st.just("signin"), user_idx, st.booleans()),
        st.tuples(st.just("advance"), advances),
    ),
    max_size=80,
)

thresholds = st.one_of(st.integers(3, 6), st.integers(3, 20))


# --- model and harness --------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> float:
        return self.now


class Model:
    def __init__(self, threshold: int) -> None:
        self.threshold = threshold
        self.failures: dict[str, list[float]] = {u: [] for u in USERS}
        self.lock_until: dict[str, float | None] = {u: None for u in USERS}
        self.notices: dict[str, int] = {u: 0 for u in USERS}
        self.locks_created: dict[str, int] = {u: 0 for u in USERS}

    def locked(self, user: str, now: float) -> bool:
        until = self.lock_until[user]
        return until is not None and now < until

    def remaining(self, user: str, now: float) -> float | None:
        return self.lock_until[user] - now if self.locked(user, now) else None  # type: ignore[operator]

    def fail(self, user: str, now: float) -> FailureOutcome:
        if self.locked(user, now):
            return FailureOutcome(locked=True, send_notice=False)
        counted = [t for t in self.failures[user] if t > now - FAILURE_WINDOW_SECONDS] + [now]
        if len(counted) >= self.threshold:
            self.lock_until[user] = now + LOCK_SECONDS
            self.failures[user] = []
            self.locks_created[user] += 1
            return FailureOutcome(locked=True, send_notice=True)
        self.failures[user] = counted
        return FailureOutcome(locked=False, send_notice=False)

    def success(self, user: str) -> None:
        self.failures[user] = []


def sign_in(lockout: InMemoryLockout, user: str, correct: bool) -> tuple[bool, FailureOutcome | None]:
    """Caller flow of the Auth_Service: refuse while locked, else record the outcome."""
    if lockout.is_locked(user):
        return False, None  # refused with the generic message, even for correct credentials
    if correct:
        lockout.record_success(user)
        return True, None
    return False, lockout.record_failure(user)


def _run(threshold: int, ops: list[tuple]) -> None:
    clock = Clock()
    lockout = InMemoryLockout(threshold=threshold, clock=clock)
    model = Model(threshold)
    notices = {u: 0 for u in USERS}

    for op in ops:
        if op[0] == "advance":
            clock.now += op[1]

        elif op[0] == "fail":
            user = USERS[op[1]]
            expected = model.fail(user, clock.now)
            outcome = lockout.record_failure(user)
            assert outcome == expected
            notices[user] += outcome.send_notice

        elif op[0] == "success":
            user = USERS[op[1]]
            was_locked = model.locked(user, clock.now)
            model.success(user)
            lockout.record_success(user)
            assert lockout.is_locked(user) == was_locked  # success never lifts a lock

        else:  # "signin"
            _, idx, correct = op
            user = USERS[idx]
            locked_before = model.locked(user, clock.now)
            accepted, outcome = sign_in(lockout, user, correct)
            if locked_before:
                assert not accepted and outcome is None
            elif correct:
                model.success(user)
                assert accepted and outcome is None
            else:
                expected = model.fail(user, clock.now)
                assert not accepted and outcome == expected
                notices[user] += outcome.send_notice  # type: ignore[union-attr]

        for user in USERS:
            assert lockout.is_locked(user) == model.locked(user, clock.now)
            assert lockout.lock_remaining(user) == model.remaining(user, clock.now)
            remaining = lockout.lock_remaining(user)
            assert remaining is None or 0 < remaining <= LOCK_SECONDS
            # Exactly one notice per lock created.
            assert notices[user] == model.locks_created[user]


# --- property -----------------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 35: Lockout
@settings(max_examples=200, deadline=None)
@given(thresholds, operations)
def test_lockout_matches_model(threshold, ops):
    """Locked iff threshold failures in a rolling 15 min with no success after, for 15 min;
    correct credentials refused while locked; one notice per lock.

    **Validates: Requirements 17.6**
    """
    _run(threshold, ops)


# --- examples -----------------------------------------------------------------------------


def test_threshold_failures_lock_and_lock_expires_after_duration():
    clock = Clock()
    lockout = InMemoryLockout(threshold=3, clock=clock)
    assert lockout.record_failure("u") == FailureOutcome(False, False)
    assert lockout.record_failure("u") == FailureOutcome(False, False)
    assert lockout.record_failure("u") == FailureOutcome(True, True)
    assert lockout.record_failure("u") == FailureOutcome(True, False)  # no second notice
    assert sign_in(lockout, "u", correct=True) == (False, None)
    clock.now += LOCK_SECONDS - 1
    assert lockout.is_locked("u")
    clock.now += 1
    assert not lockout.is_locked("u")
    # The counter was cleared when the lock was set.
    assert lockout.record_failure("u") == FailureOutcome(False, False)


def test_success_resets_counter_and_old_failures_drop_out():
    clock = Clock()
    lockout = InMemoryLockout(threshold=3, clock=clock)
    lockout.record_failure("u")
    lockout.record_failure("u")
    lockout.record_success("u")
    assert lockout.record_failure("u") == FailureOutcome(False, False)
    clock.now += FAILURE_WINDOW_SECONDS  # the failure above is now exactly 15 min old
    assert lockout.record_failure("u") == FailureOutcome(False, False)
    assert lockout.record_failure("u") == FailureOutcome(False, False)  # old one no longer counts
    assert lockout.record_failure("u") == FailureOutcome(True, True)
