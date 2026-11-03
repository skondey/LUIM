"""Unit tests for ddi_ai.billing.caps (Req 11.6, 11.11, 27.2, 27.3, 28.6, 28.7)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from ddi_ai.billing.caps import (
    CapLimits,
    CapRefused,
    CapService,
    CapValueError,
    InMemoryAlertSink,
    InMemoryCostUsageStore,
    period_key,
    reset_time,
    to_usd,
)

T0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
D = Decimal


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def service(limits: CapLimits, clock: Clock | None = None) -> tuple[CapService, InMemoryAlertSink]:
    sink = InMemoryAlertSink()
    return CapService(InMemoryCostUsageStore(), limits, alerts=sink, clock=clock or Clock()), sink


GEN = CapLimits(gen_user=D("10"), gen_platform=D("1000"))


# --- reset_time / period_key --------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "now", "expected"),
    [
        ("month", datetime(2026, 12, 31, 23, 59, 59, 999999, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)),
        ("month", datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 2, 1, tzinfo=UTC)),
        ("month", datetime(2028, 2, 29, 8, tzinfo=UTC), datetime(2028, 3, 1, tzinfo=UTC)),
        ("gen_user", datetime(2026, 6, 30, 23, 59, tzinfo=UTC), datetime(2026, 7, 1, tzinfo=UTC)),
        ("asst_platform", datetime(2026, 6, 1, tzinfo=UTC), datetime(2026, 7, 1, tzinfo=UTC)),
        ("day", datetime(2026, 3, 31, 23, 59, 59, tzinfo=UTC), datetime(2026, 4, 1, tzinfo=UTC)),
        ("day", datetime(2026, 4, 1, tzinfo=UTC), datetime(2026, 4, 2, tzinfo=UTC)),
        ("asst_user", datetime(2026, 12, 31, 12, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)),
        ("asst_ip", datetime(2026, 5, 5, 0, 0, 1, tzinfo=UTC), datetime(2026, 5, 6, tzinfo=UTC)),
    ],
)
def test_reset_time_boundaries(kind: str, now: datetime, expected: datetime) -> None:
    assert reset_time(kind, now) == expected
    assert reset_time(kind, now).tzinfo == UTC


def test_reset_time_converts_to_utc_first() -> None:
    # 2026-04-30 22:30 at UTC-5 is 2026-05-01 03:30 UTC.
    local = datetime(2026, 4, 30, 22, 30, tzinfo=timezone(timedelta(hours=-5)))
    assert reset_time("day", local) == datetime(2026, 5, 2, tzinfo=UTC)
    assert reset_time("month", local) == datetime(2026, 6, 1, tzinfo=UTC)
    assert period_key("asst_user", local) == "2026-05-01"
    assert period_key("gen_user", local) == "2026-05"


def test_reset_time_rejects_naive_and_unknown_kind() -> None:
    with pytest.raises(CapValueError):
        reset_time("day", datetime(2026, 1, 1))
    with pytest.raises(CapValueError):
        reset_time("week", T0)


def test_to_usd_rounds_up_to_six_places() -> None:
    assert to_usd("0.0000001") == D("0.000001")
    assert to_usd(0.1) == D("0.100000")
    with pytest.raises(CapValueError):
        to_usd("-0.01")


# --- unset vs 0 vs reached ----------------------------------------------------------------


async def test_unset_cap_refuses_generation() -> None:
    caps, _ = service(CapLimits(gen_platform=D("1000")))  # per-user cap not configured
    decision = await caps.check_generation(uuid.uuid4())
    assert not decision.allowed
    assert decision.blocking is not None
    assert decision.blocking.kind == "gen_user"
    assert decision.blocking.state == "unset"
    assert decision.blocking.name == "billing.monthly_caps_usd.per_user"
    assert decision.blocking.resets_at == datetime(2027, 1, 1, tzinfo=UTC)
    with pytest.raises(CapRefused):
        decision.raise_if_refused()


async def test_zero_cap_disables_activity() -> None:
    caps, sink = service(CapLimits(gen_user=D("10"), gen_platform=D("0")))
    user = uuid.uuid4()
    decision = await caps.check_generation(user)
    assert not decision.allowed
    assert decision.blocking is not None
    assert (decision.blocking.kind, decision.blocking.state) == ("gen_platform", "disabled")
    await caps.record_generation(user, "1.00")
    assert not any(kind == "cap_80" and p["kind"] == "gen_platform" for kind, p in sink.sent)


async def test_configured_caps_allow_until_100_percent() -> None:
    caps, _ = service(GEN)
    user = uuid.uuid4()
    assert (await caps.check_generation(user)).allowed
    await caps.record_generation(user, "9.999999")
    assert (await caps.check_generation(user)).allowed
    await caps.record_generation(user, "0.000001")
    decision = await caps.check_generation(user)
    assert not decision.allowed
    assert decision.blocking is not None
    assert (decision.blocking.kind, decision.blocking.state) == ("gen_user", "reached")
    # Another user is still allowed: the platform cap is far away.
    assert (await caps.check_generation(uuid.uuid4())).allowed


async def test_raising_cap_above_spend_reopens() -> None:
    limits = {"value": GEN}
    caps = CapService(InMemoryCostUsageStore(), lambda: limits["value"], clock=Clock())
    user = uuid.uuid4()
    await caps.record_generation(user, "10")
    assert not (await caps.check_generation(user)).allowed
    limits["value"] = CapLimits(gen_user=D("20"), gen_platform=D("1000"))
    assert (await caps.check_generation(user)).allowed


async def test_platform_cap_blocks_every_user() -> None:
    caps, _ = service(CapLimits(gen_user=D("100"), gen_platform=D("5")))
    await caps.record_generation(uuid.uuid4(), "5")
    decision = await caps.check_generation(uuid.uuid4())
    assert decision.blocking is not None
    assert (decision.blocking.kind, decision.blocking.state) == ("gen_platform", "reached")


# --- alerts -------------------------------------------------------------------------------


async def test_80_percent_alert_sent_exactly_once_per_period() -> None:
    clock = Clock()
    caps, sink = service(GEN, clock)
    user = uuid.uuid4()
    await caps.record_generation(user, "7.99")
    assert sink.sent == []
    await caps.record_generation(user, "0.01")
    await caps.record_generation(user, "0.50")
    await caps.record_generation(user, "0.50")
    user_80 = [p for kind, p in sink.sent if kind == "cap_80" and p["kind"] == "gen_user"]
    assert len(user_80) == 1
    payload = user_80[0]
    assert payload["cap"] == "billing.monthly_caps_usd.per_user"
    assert payload["scope_id"] == str(user)
    assert payload["period"] == "2026-12"
    assert D(payload["spend_usd"]) == D("8.00")
    assert D(payload["cap_usd"]) == D("10")

    clock.now = datetime(2027, 1, 1, tzinfo=UTC)  # new period: spend resets, alert may fire again
    assert (await caps.check_generation(user)).allowed
    await caps.record_generation(user, "8")
    assert len([p for kind, p in sink.sent if kind == "cap_80" and p["kind"] == "gen_user"]) == 2


async def test_100_percent_alert_once_and_jump_sends_both_levels() -> None:
    caps, sink = service(GEN)
    user = uuid.uuid4()
    await caps.record_generation(user, "12")  # straight past 80% and 100%
    await caps.record_generation(user, "1")
    kinds = [kind for kind, p in sink.sent if p["kind"] == "gen_user"]
    assert kinds == ["cap_80", "cap_100"]


async def test_unset_cap_sends_no_alert() -> None:
    caps, sink = service(CapLimits(gen_platform=D("1000")))
    await caps.record_generation(uuid.uuid4(), "50")
    assert sink.sent == []


async def test_alert_sink_failure_keeps_recorded_spend() -> None:
    class Failing:
        async def send_alert(self, kind: str, payload: object) -> None:
            raise RuntimeError("smtp down")

    store = InMemoryCostUsageStore()
    caps = CapService(store, GEN, alerts=Failing(), clock=Clock())
    user = uuid.uuid4()
    await caps.record_generation(user, "9")
    assert (await store.get("gen_user", str(user), "2026-12")).usd == D("9")


# --- Assistant caps -----------------------------------------------------------------------


ASST = CapLimits(asst_user=D("0.50"), asst_ip=D("0.10"), asst_platform=D("100.00"))


async def test_assistant_daily_user_cap_resets_at_midnight() -> None:
    clock = Clock(datetime(2026, 12, 15, 23, 0, tzinfo=UTC))
    caps, _ = service(ASST, clock)
    user = uuid.uuid4()
    await caps.record_assistant("0.50", user_id=user)
    decision = await caps.check_assistant(user_id=user)
    assert decision.blocking is not None
    assert decision.blocking.kind == "asst_user"
    assert decision.blocking.resets_at == datetime(2026, 12, 16, tzinfo=UTC)
    clock.now = datetime(2026, 12, 16, tzinfo=UTC)
    assert (await caps.check_assistant(user_id=user)).allowed


async def test_assistant_ip_and_platform_scopes() -> None:
    caps, sink = service(ASST)
    await caps.record_assistant("0.10", ip_key="ipidx-1")
    assert not (await caps.check_assistant(ip_key="ipidx-1")).allowed
    assert (await caps.check_assistant(ip_key="ipidx-2")).allowed
    assert {p["kind"] for _, p in sink.sent} == {"asst_ip"}
    with pytest.raises(CapValueError):
        await caps.check_assistant()
    with pytest.raises(CapValueError):
        await caps.check_assistant(user_id=uuid.uuid4(), ip_key="ipidx-1")


async def test_assistant_platform_monthly_cap() -> None:
    caps, _ = service(CapLimits(asst_user=D("1000"), asst_ip=D("1000"), asst_platform=D("1.00")))
    await caps.record_assistant("1.00", user_id=uuid.uuid4())
    decision = await caps.check_assistant(ip_key="ipidx-9")
    assert decision.blocking is not None
    assert (decision.blocking.kind, decision.blocking.period) == ("asst_platform", "2026-12")
    assert decision.blocking.resets_at == datetime(2027, 1, 1, tzinfo=UTC)
