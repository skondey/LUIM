"""Unit tests for ddi_ai.security.anomaly (Req 18.3, 23.1)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from ddi_ai.accounts.sessions import RefreshReuseDetected
from ddi_ai.config.schema import AlertsSection
from ddi_ai.security.anomaly import (
    DATA_EXPORTS_PLATFORM,
    FAILED_SIGNINS_ACCOUNT,
    FAILED_SIGNINS_PLATFORM,
    REFRESH_TOKEN_REUSE,
    WEBHOOK_SIGNATURE_FAILURES,
    AnomalyDetector,
    InMemoryAnomalyStore,
    rules_from_config,
    valid_subject,
)

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self, at: datetime = T0) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at

    def advance(self, **kwargs: float) -> None:
        self.at += timedelta(**kwargs)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def detector(clock: Clock) -> AnomalyDetector:
    return AnomalyDetector(InMemoryAnomalyStore(), clock=clock)


def kinds(anomalies) -> list[str]:
    return [a.kind for a in anomalies]


def test_rules_use_alerts_config_defaults_and_overrides() -> None:
    defaults = rules_from_config()
    assert defaults[FAILED_SIGNINS_PLATFORM].threshold == 50
    assert defaults[FAILED_SIGNINS_PLATFORM].window_s == 300
    assert defaults[FAILED_SIGNINS_ACCOUNT].threshold == 10
    assert defaults[FAILED_SIGNINS_ACCOUNT].per_account
    assert (defaults[DATA_EXPORTS_PLATFORM].threshold, defaults[DATA_EXPORTS_PLATFORM].window_s) == (5, 3600)
    assert (defaults[WEBHOOK_SIGNATURE_FAILURES].threshold, defaults[WEBHOOK_SIGNATURE_FAILURES].window_s) == (10, 900)

    custom = rules_from_config(AlertsSection(webhook_sig_failures_15m=3))
    assert custom[WEBHOOK_SIGNATURE_FAILURES].threshold == 3


def test_alert_only_when_count_exceeds_threshold(detector: AnomalyDetector) -> None:
    for _ in range(50):
        detector.record_failed_signin()
    assert detector.evaluate() == []  # 50 is not "more than 50"

    detector.record_failed_signin()
    [anomaly] = detector.evaluate()
    payload = anomaly.payload()
    assert payload["anomaly"] == FAILED_SIGNINS_PLATFORM
    assert payload["observed_count"] == 51
    assert payload["threshold"] == 50
    assert payload["window_s"] == 300 and payload["window"] == "5 min"
    assert payload["detected_at"] == "2026-03-01T12:00:00Z"


def test_at_most_one_alert_per_type_per_window(detector: AnomalyDetector, clock: Clock) -> None:
    for _ in range(11):
        detector.record_webhook_signature_failure()
    assert kinds(detector.evaluate()) == [WEBHOOK_SIGNATURE_FAILURES]

    detector.record_webhook_signature_failure()
    clock.advance(minutes=5)
    assert detector.evaluate() == []  # still inside the 15-minute dedupe window

    clock.advance(minutes=10)  # dedupe expired, but the old events left the window too
    assert detector.evaluate() == []

    for _ in range(11):
        detector.record_webhook_signature_failure()
    assert kinds(detector.evaluate()) == [WEBHOOK_SIGNATURE_FAILURES]


def test_sliding_window_drops_old_events(detector: AnomalyDetector, clock: Clock) -> None:
    for _ in range(4):
        detector.record_data_export()
    clock.advance(minutes=59)
    detector.record_data_export()
    detector.record_data_export()
    [anomaly] = detector.evaluate()  # 6 within the last hour
    assert anomaly.kind == DATA_EXPORTS_PLATFORM and anomaly.observed_count == 6

    other = AnomalyDetector(InMemoryAnomalyStore(), clock=clock)
    for _ in range(4):
        other.record_data_export(at=clock() - timedelta(hours=1))  # exactly one window ago: not counted
    other.record_data_export()
    other.record_data_export()
    assert other.evaluate() == []


def test_per_account_alert_lists_user_ids_only(detector: AnomalyDetector) -> None:
    attacked, other = str(uuid.uuid4()), str(uuid.uuid4())
    for _ in range(11):
        detector.record_failed_signin(attacked)
    for _ in range(3):
        detector.record_failed_signin(other)

    [anomaly] = detector.evaluate()
    assert anomaly.kind == FAILED_SIGNINS_ACCOUNT
    payload = anomaly.payload()
    assert payload["user_ids"] == [attacked]
    assert payload["accounts"] == [{"user_id": attacked, "count": 11}]
    assert payload["observed_count"] == 11 and payload["threshold"] == 10
    assert "@" not in json.dumps(payload)


def test_email_subject_is_not_counted_per_account(detector: AnomalyDetector) -> None:
    for _ in range(11):
        detector.record_failed_signin("victim@example.com")
    assert detector.evaluate() == []
    assert detector.store.subjects(FAILED_SIGNINS_ACCOUNT) == []
    assert detector.store.count(FAILED_SIGNINS_PLATFORM, "platform", T0.timestamp(), 300) == 11
    with pytest.raises(ValueError):
        valid_subject("victim@example.com")


def test_every_refresh_reuse_occurrence_alerts(detector: AnomalyDetector, clock: Clock) -> None:
    user = str(uuid.uuid4())
    event = RefreshReuseDetected(
        user_id=user,
        session_id=str(uuid.uuid4()),
        family_id=str(uuid.uuid4()),
        revoked_session_ids=(str(uuid.uuid4()), str(uuid.uuid4())),
        detected_at=clock() - timedelta(seconds=30),
    )
    detector.on_reuse(event)
    detector.record_refresh_reuse({"user_id": user, "detected_at": clock()})

    anomalies = detector.evaluate()
    assert kinds(anomalies) == [REFRESH_TOKEN_REUSE, REFRESH_TOKEN_REUSE]
    first = anomalies[0].payload()
    assert first["user_ids"] == [user]
    assert first["revoked_sessions"] == 2
    assert first["window"] == "every occurrence"
    assert first["detected_at"] == "2026-03-01T11:59:30Z"
    assert "session_id" not in first
    assert detector.evaluate() == []  # each occurrence is raised once


def test_recording_never_raises_when_store_is_down(detector: AnomalyDetector) -> None:
    detector.store.unavailable = True
    detector.record_failed_signin(str(uuid.uuid4()))
    detector.record_data_export()
    detector.record_webhook_signature_failure()
    detector.record_refresh_reuse({"user_id": "u1", "detected_at": T0})
    assert detector.evaluate() == []
