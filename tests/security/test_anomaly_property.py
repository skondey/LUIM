"""Property test: anomaly alert thresholds and dedupe (paid-access task 11.6; Req 23.1).

Random streams of failed sign-ins (with and without a known account), data
exports, webhook signature failures and evaluation ticks run against an
:class:`AnomalyDetector` on an :class:`InMemoryAnomalyStore` with an injected
clock and drawn thresholds and windows. A reference model computed here, from
the property only, predicts every evaluation:

* a counted type is raised iff its count in ``(t - window, t]`` exceeds the
  threshold (per account for ``failed_signins_account``);
* a raised type is not raised again until one window length has passed, so
  repeated evaluation inside the dedupe window yields one alert;
* payloads identify users by user id only.

Timestamps are whole seconds after ``T0``, so window boundaries (an event
exactly ``window`` old) are hit exactly.
"""

# Feature: paid-access-security-and-assistant, Property 70: Anomaly alert thresholds and dedupe

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.security.anomaly import (
    COUNTED_KINDS,
    DATA_EXPORTS_PLATFORM,
    FAILED_SIGNINS_ACCOUNT,
    FAILED_SIGNINS_PLATFORM,
    WEBHOOK_SIGNATURE_FAILURES,
    AnomalyDetector,
    AnomalyRule,
    InMemoryAnomalyStore,
)

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
USERS = tuple(str(uuid.UUID(int=i + 1)) for i in range(3))
PLATFORM_KINDS = (FAILED_SIGNINS_PLATFORM, DATA_EXPORTS_PLATFORM, WEBHOOK_SIGNATURE_FAILURES)


class Clock:
    def __init__(self) -> None:
        self.offset = 0  # whole seconds after T0

    def __call__(self) -> datetime:
        return T0 + timedelta(seconds=self.offset)


actions = st.one_of(
    st.tuples(st.just("signin"), st.sampled_from((None, *USERS))),
    st.tuples(st.just("export"), st.none()),
    st.tuples(st.just("webhook"), st.none()),
    st.tuples(st.just("eval"), st.none()),
)
steps = st.lists(st.tuples(st.integers(0, 40), actions), min_size=1, max_size=80)
rule_params = st.fixed_dictionaries(
    {kind: st.tuples(st.integers(0, 4), st.integers(1, 90)) for kind in COUNTED_KINDS}
)


def make_rules(params: dict[str, tuple[int, int]]) -> dict[str, AnomalyRule]:
    return {
        kind: AnomalyRule(kind, threshold, window, f"alerts.{kind}", per_account=kind == FAILED_SIGNINS_ACCOUNT)
        for kind, (threshold, window) in params.items()
    }


@settings(max_examples=200, deadline=None)
@given(params=rule_params, script=steps)
def test_alerts_raised_iff_over_threshold_once_per_window(params, script) -> None:
    """**Validates: Requirements 23.1**"""
    clock = Clock()
    detector = AnomalyDetector(InMemoryAnomalyStore(), make_rules(params), clock=clock)

    # Reference model: event times per (kind, subject) and dedupe expiry per kind.
    events: dict[tuple[str, str], list[int]] = {}
    claimed_until: dict[str, int] = {}
    alert_times: dict[str, list[int]] = {kind: [] for kind in COUNTED_KINDS}

    def model_add(kind: str, subject: str) -> None:
        events.setdefault((kind, subject), []).append(clock.offset)

    def model_count(kind: str, subject: str, now: int) -> int:
        window = params[kind][1]
        return sum(1 for ts in events.get((kind, subject), []) if ts > now - window)

    for gap, (action, user_id) in script:
        clock.offset += gap
        now = clock.offset
        if action == "signin":
            detector.record_failed_signin(user_id)
            model_add(FAILED_SIGNINS_PLATFORM, "platform")
            if user_id is not None:
                model_add(FAILED_SIGNINS_ACCOUNT, user_id)
            continue
        if action == "export":
            detector.record_data_export()
            model_add(DATA_EXPORTS_PLATFORM, "platform")
            continue
        if action == "webhook":
            detector.record_webhook_signature_failure()
            model_add(WEBHOOK_SIGNATURE_FAILURES, "platform")
            continue

        raised = detector.evaluate()
        by_kind = {a.kind: a for a in raised}
        assert len(by_kind) == len(raised), "at most one alert per type per evaluation"

        for kind in COUNTED_KINDS:
            threshold, window = params[kind]
            if kind == FAILED_SIGNINS_ACCOUNT:
                counts = {u: model_count(kind, u, now) for u in USERS}
                offenders = sorted(
                    ((u, n) for u, n in counts.items() if n > threshold), key=lambda item: (-item[1], item[0])
                )
                over = bool(offenders)
            else:
                observed = model_count(kind, "platform", now)
                over = observed > threshold
            expected = over and now >= claimed_until.get(kind, now)
            assert (kind in by_kind) == expected, (kind, now, params[kind])
            if not expected:
                continue

            claimed_until[kind] = now + window
            alert_times[kind].append(now)
            anomaly = by_kind[kind]
            assert anomaly.threshold == threshold
            assert anomaly.window_s == window
            if kind == FAILED_SIGNINS_ACCOUNT:
                assert anomaly.accounts == tuple(offenders)
                assert anomaly.observed_count == offenders[0][1]
            else:
                assert anomaly.observed_count == observed
                assert anomaly.accounts == ()

            payload = anomaly.payload()
            assert set(payload.get("user_ids", [])) <= set(USERS)
            assert "@" not in json.dumps(payload)

    # Dedupe: two alerts of one type are at least one window apart.
    for kind, times in alert_times.items():
        window = params[kind][1]
        assert all(later - earlier >= window for earlier, later in zip(times, times[1:]))


@settings(max_examples=150, deadline=None)
@given(
    kind=st.sampled_from(PLATFORM_KINDS),
    threshold=st.integers(0, 5),
    window=st.integers(2, 900),
    extra=st.integers(0, 5),
    eval_offsets=st.lists(st.integers(0, 10_000), min_size=2, max_size=10),
)
def test_repeated_evaluation_within_window_yields_one_alert(kind, threshold, window, extra, eval_offsets) -> None:
    """Exactly threshold+1+extra events at one instant, then evaluations spread
    over ``[0, window)`` after it: one alert in total, on the first evaluation.
    With exactly ``threshold`` events nothing is raised.

    **Validates: Requirements 23.1**
    """
    record = {
        FAILED_SIGNINS_PLATFORM: lambda d: d.record_failed_signin(),
        DATA_EXPORTS_PLATFORM: lambda d: d.record_data_export(),
        WEBHOOK_SIGNATURE_FAILURES: lambda d: d.record_webhook_signature_failure(),
    }[kind]
    rules = {kind: AnomalyRule(kind, threshold, window, f"alerts.{kind}")}
    offsets = sorted({o % window for o in eval_offsets} | {0})

    clock = Clock()
    at_threshold = AnomalyDetector(InMemoryAnomalyStore(), rules, clock=clock)
    for _ in range(threshold):
        record(at_threshold)
    for offset in offsets:
        assert at_threshold.evaluate(T0 + timedelta(seconds=offset)) == []

    over = AnomalyDetector(InMemoryAnomalyStore(), rules, clock=clock)
    for _ in range(threshold + 1 + extra):
        record(over)
    raised = [(offset, over.evaluate(T0 + timedelta(seconds=offset))) for offset in offsets]
    alerts = [(offset, a) for offset, found in raised for a in found]
    assert len(alerts) == 1
    first_offset, anomaly = alerts[0]
    assert first_offset == 0
    assert anomaly.kind == kind
    assert anomaly.observed_count == threshold + 1 + extra
