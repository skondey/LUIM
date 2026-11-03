"""Anomaly and alert hooks wired into the request path (paid-access task 11.5; Req 18.3, 20.8, 23.1)."""

from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from ddi_ai.accounts.service import AdminActionRejected, SignInFailed  # noqa: E402
from ddi_ai.accounts.sessions import RefreshRejected, SessionManager  # noqa: E402
from ddi_ai.admin import AdminService, CapLimitsCache, InMemoryAdminStore  # noqa: E402
from ddi_ai.billing.caps import CapLimits  # noqa: E402
from ddi_ai.billing.webhooks import InMemoryWebhookStore, WebhookService, signature_header  # noqa: E402
from ddi_ai.security.alerts import (  # noqa: E402
    KIND_AUDIT_WRITE_FAILED,
    AlertDispatcher,
    InMemoryAlertStore,
    InMemoryOutOfBandQueue,
)
from ddi_ai.security.anomaly import (  # noqa: E402
    FAILED_SIGNINS_ACCOUNT,
    FAILED_SIGNINS_PLATFORM,
    PLATFORM_SUBJECT,
    REFRESH_TOKEN_REUSE,
    WEBHOOK_SIGNATURE_FAILURES,
    AnomalyDetector,
    InMemoryAnomalyStore,
)
from ddi_ai.security.crypto import Envelope  # noqa: E402
from tests.api.auth_stack import INDEX_KEY, KEK, PASSWORD, AuthStack, build_auth_stack  # noqa: E402

LEARNER = "learner@example.com"
WEBHOOK_SECRET = "whsec_test_" + "s" * 32
REASON = "support case 1234 resolved"
IP = "203.0.113.7"


class Broken:
    """A detector whose every hook raises (the request path must not notice)."""

    def __getattr__(self, name: str):
        def fail(*args, **kwargs):
            raise RuntimeError("detector down")

        return fail


@pytest.fixture
def stack() -> AuthStack:
    return build_auth_stack()


@pytest.fixture
def detector(stack: AuthStack) -> AnomalyDetector:
    return AnomalyDetector(InMemoryAnomalyStore(), clock=stack.clock)


def count(detector: AnomalyDetector, kind: str, subject: str, window_s: float) -> int:
    return detector.store.count(kind, subject, detector.clock().timestamp(), window_s)


# ------------------------------------------------------------------ failed sign-ins


async def test_failed_signins_are_counted_per_platform_and_account(stack: AuthStack, detector) -> None:
    uid = stack.add_account(LEARNER, "student")
    stack.service.detector = detector

    with pytest.raises(SignInFailed):
        await stack.service.sign_in(LEARNER, "wrong password entirely")
    with pytest.raises(SignInFailed):
        await stack.service.sign_in("nobody@example.com", PASSWORD)

    assert count(detector, FAILED_SIGNINS_PLATFORM, PLATFORM_SUBJECT, 300) == 2
    assert count(detector, FAILED_SIGNINS_ACCOUNT, str(uid), 300) == 1
    assert detector.store.subjects(FAILED_SIGNINS_ACCOUNT) == [str(uid)]  # never the submitted address

    await stack.service.sign_in(LEARNER, PASSWORD)  # a success is not counted
    assert count(detector, FAILED_SIGNINS_PLATFORM, PLATFORM_SUBJECT, 300) == 2


async def test_broken_detector_does_not_change_the_signin_outcome(stack: AuthStack) -> None:
    stack.add_account(LEARNER, "student")
    stack.service.detector = Broken()

    with pytest.raises(SignInFailed):
        await stack.service.sign_in(LEARNER, "wrong password entirely")


# ------------------------------------------------------------------ refresh-token reuse


async def test_refresh_reuse_reaches_the_detector(stack: AuthStack, detector) -> None:
    uid = stack.add_account(LEARNER, "student")
    manager = SessionManager(stack.session_store, stack.keyring, on_reuse=detector.on_reuse, clock=stack.clock)
    first = await manager.create(uid)
    await manager.refresh(first.refresh_token)

    with pytest.raises(RefreshRejected):
        await manager.refresh(first.refresh_token)

    [reuse] = [a for a in detector.evaluate() if a.kind == REFRESH_TOKEN_REUSE]
    assert reuse.user_ids == (str(uid),)


# ------------------------------------------------------------------ webhook signatures


def webhook_service(stack: AuthStack, detector: object) -> WebhookService:
    envelope = Envelope(KEK)
    envelope.create_data_key("billing")
    envelope.create_data_key("payment")
    return WebhookService(
        store=InMemoryWebhookStore(clock=stack.clock), envelope=envelope, webhook_secret=WEBHOOK_SECRET,
        plans=[], index_key=INDEX_KEY, clock=stack.clock, detector=detector,
    )


async def test_webhook_signature_failures_are_counted(stack: AuthStack, detector) -> None:
    service = webhook_service(stack, detector)
    stamp = int(stack.clock.ts())
    raw = json.dumps({"id": "evt_1", "type": "invoice.paid", "created": stamp, "data": {}}).encode()

    assert (await service.receive(raw, signature_header("whsec_wrong_" + "x" * 32, raw, stamp))).status_code == 400
    assert (await service.receive(raw, None)).status_code == 400
    # A correctly signed but unparsable body is not a signature failure.
    bad = b"[]"
    assert (await service.receive(bad, signature_header(WEBHOOK_SECRET, bad, stamp))).status_code == 400

    assert count(detector, WEBHOOK_SIGNATURE_FAILURES, PLATFORM_SUBJECT, 900) == 2


async def test_broken_detector_does_not_change_the_webhook_answer(stack: AuthStack) -> None:
    service = webhook_service(stack, Broken())
    ack = await service.receive(b"{}", "t=1,v1=" + "0" * 64)
    assert ack.status_code == 400 and ack.error == "invalid_signature"


# ------------------------------------------------------------------ admin audit-write failure


async def test_admin_audit_write_failure_goes_out_of_band(stack: AuthStack) -> None:
    admin_id = stack.add_account("root@example.com", "admin")
    alert_store, oob = InMemoryAlertStore(), InMemoryOutOfBandQueue()
    admin = AdminService(
        InMemoryAdminStore(accounts=stack.accounts, audit=stack.audit, clock=stack.clock),
        auth=stack.service,
        accounts=stack.accounts,
        envelope=stack.service.envelope,
        caps=CapLimitsCache(CapLimits(gen_user=Decimal("10"), gen_platform=Decimal("500"))),
        index_key=INDEX_KEY,
        alerts=AlertDispatcher(alert_store, out_of_band=oob, clock=stack.clock),
        clock=stack.clock,
    )
    stack.audit.unavailable = True

    with pytest.raises(AdminActionRejected) as caught:
        await admin.change_cap(admin_id, "gen_user", "20", reason=REASON, ip=IP)

    assert caught.value.code == "not_recorded"
    [item] = oob.items
    assert item["kind"] == KIND_AUDIT_WRITE_FAILED and item["payload"]["actor_id"] == str(admin_id)
    assert alert_store.alerts == {}  # the Audit_Log-backed path was not relied on


# ------------------------------------------------------------------ wiring helper


def test_one_detector_is_built_and_kept_on_state() -> None:
    pytest.importorskip("redis", reason="redis (requirements.txt) is required")
    from ddi_ai.api.wiring import anomaly_detector
    from ddi_ai.security.anomaly import RedisAnomalyStore
    from tests.unit.api_helpers import make_config

    config = make_config()
    state = SimpleNamespace()
    first = anomaly_detector(state, config)
    assert isinstance(first, AnomalyDetector) and isinstance(first.store, RedisAnomalyStore)
    assert anomaly_detector(state, config) is first is state.anomaly_detector

    preset = SimpleNamespace(anomaly_detector=AnomalyDetector(InMemoryAnomalyStore()))
    assert anomaly_detector(preset, config) is preset.anomaly_detector
