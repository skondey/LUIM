"""Plan loading and minor-unit conversion (paid-access-security-and-assistant task 9.1; Req 8.1-8.3)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from ddi_ai.billing.plans import Plan, from_minor, load_plans, to_minor
from ddi_ai.config.loader import load_config
from ddi_ai.config.schema import BillingSection

COURSE = {"id": "docker", "type": "course", "name": "Docker", "price": "49.00", "currency": "USD", "course_slug": "docker"}
SUB = {"id": "monthly", "type": "subscription", "name": "Monthly", "price": "19.00", "currency": "USD", "period_months": 1}
PACK = {"id": "c1000", "type": "credit_pack", "name": "1000 Credits", "price": "10.00", "currency": "EUR", "credits": 1000}


def _one(entry: dict) -> tuple[list[Plan], list]:
    return load_plans([entry])


def _reasons(entry: dict) -> str:
    valid, rejected = _one(entry)
    assert valid == [] and len(rejected) == 1
    return "; ".join(rejected[0].reasons)


def test_dev_profile_plans_all_valid():
    valid, rejected = load_plans(load_config("dev", env={}))
    assert rejected == []
    assert [(p.id, p.type) for p in valid] == [
        ("dev-docker", "course"),
        ("dev-monthly", "subscription"),
        ("dev-credits-1000", "credit_pack"),
    ]
    sub = valid[1]
    assert (sub.price, sub.price_text, sub.period_months, sub.credits) == (Decimal("19.00"), "19.00", 1, 500)
    assert valid[0].course_slug == "docker" and valid[0].unit_amount == 4900


def test_accepts_section_list_and_none():
    assert [p.id for p in load_plans(BillingSection(plans=[PACK]))[0]] == ["c1000"]
    assert [p.id for p in load_plans([COURSE, SUB])[0]] == ["docker", "monthly"]
    assert load_plans(None) == ([], [])
    assert load_plans(BillingSection(plans=None)) == ([], [])
    assert load_plans([]) == ([], [])  # Req 8.2: pricing page shows "no plans" message


def test_price_text_kept_exactly_as_configured():
    (plan,), _ = _one({**SUB, "price": "19.5"})
    assert plan.price_text == "19.5" and plan.price == Decimal("19.5")
    (plan,), _ = _one({**SUB, "price": 25})
    assert plan.price_text == "25"
    (plan,), _ = _one({**SUB, "price": 19.99})  # unquoted YAML float, read from its text
    assert plan.price == Decimal("19.99")


@pytest.mark.parametrize("price", ["0.01", "99999.99", "1", "0.10"])
def test_price_bounds_accepted(price):
    valid, rejected = _one({**SUB, "price": price})
    assert rejected == [] and valid[0].price == Decimal(price)


@pytest.mark.parametrize(
    ("price", "reason"),
    [
        ("0", "greater than 0"),
        ("0.00", "greater than 0"),
        ("100000.00", "at most 99999.99"),
        ("1.005", "at most two decimal places"),
        ("-1", "plain decimal number"),
        ("1e3", "plain decimal number"),
        (" 19.00", "plain decimal number"),
        ("NaN", "plain decimal number"),
        (True, "required"),
        (None, "required"),
    ],
)
def test_price_bounds_rejected(price, reason):
    assert reason in _reasons({**SUB, "price": price})


def test_name_bounds():
    assert _one({**SUB, "name": "x" * 80})[1] == []
    assert "name" in _reasons({**SUB, "name": "x" * 81})
    assert "name" in _reasons({**SUB, "name": ""})
    assert "name" in _reasons({**SUB, "name": "   "})


@pytest.mark.parametrize("currency", ["usd", "US", "USDD", "ABC", None, 840])
def test_currency_must_be_iso_4217_upper_case(currency):
    assert "currency" in _reasons({**SUB, "currency": currency})


@pytest.mark.parametrize(("months", "ok"), [(1, True), (12, True), (0, False), (13, False), (1.5, False), (True, False)])
def test_subscription_period_bounds(months, ok):
    valid, rejected = _one({**SUB, "period_months": months})
    assert bool(valid) is ok and bool(rejected) is not ok


@pytest.mark.parametrize(("credits", "ok"), [(1, True), (1_000_000, True), (0, False), (1_000_001, False), ("10", False)])
def test_credit_pack_credit_bounds(credits, ok):
    valid, _ = _one({**PACK, "credits": credits})
    assert bool(valid) is ok


def test_required_fields_per_type():
    assert "period_months is required" in _reasons({k: v for k, v in SUB.items() if k != "period_months"})
    assert "credits is required" in _reasons({k: v for k, v in PACK.items() if k != "credits"})
    assert "course_slug is required" in _reasons({k: v for k, v in COURSE.items() if k != "course_slug"})
    for field in ("id", "type", "name", "price", "currency"):
        _reasons({k: v for k, v in SUB.items() if k != field})  # each one is required


def test_subscription_credits_optional():
    (plan,), _ = _one({**SUB, "credits": 500})
    assert plan.credits == 500
    (plan,), _ = _one(SUB)
    assert plan.credits is None


def test_fields_of_other_types_rejected():
    assert "not allowed for type course" in _reasons({**COURSE, "credits": 10})
    assert "not allowed for type credit_pack" in _reasons({**PACK, "period_months": 1})
    assert "not allowed for type subscription" in _reasons({**SUB, "course_slug": "docker"})
    assert _one({**COURSE, "credits": None})[1] == []  # empty YAML value counts as absent


def test_unknown_type_field_and_course_reference():
    assert "type must be one of" in _reasons({**SUB, "type": "lifetime"})
    assert "unknown field(s): credit" in _reasons({**PACK, "credit": 5})
    assert "exactly one Catalogue course" in _reasons({**COURSE, "course_slug": ["docker", "devops"]})
    assert "exactly one Catalogue course" in _reasons({**COURSE, "course_slug": "Docker Course"})


def test_invalid_entries_dropped_others_kept_in_order():
    valid, rejected = load_plans([COURSE, "not-a-dict", {**SUB, "price": "0"}, PACK])
    assert [p.id for p in valid] == ["docker", "c1000"]
    assert [(e.index, e.plan_id) for e in rejected] == [(1, None), (2, "monthly")]
    assert rejected[1].message.startswith("billing.plans[2] ('monthly') rejected: ")


def test_duplicate_ids_reject_every_copy():
    valid, rejected = load_plans([SUB, {**SUB, "name": "Monthly again"}, PACK])
    assert [p.id for p in valid] == ["c1000"]
    assert [e.index for e in rejected] == [0, 1]
    assert all("more than one plan" in e.reasons[-1] for e in rejected)


def test_zero_decimal_currency_needs_whole_price():
    (plan,), _ = _one({**PACK, "currency": "JPY", "price": "1500"})
    assert plan.unit_amount == 1500
    assert "whole amount for JPY" in _reasons({**PACK, "currency": "JPY", "price": "1500.50"})
    assert _one({**PACK, "currency": "JPY", "price": "1500.00"})[1] == []


@pytest.mark.parametrize(
    ("price", "currency", "minor"),
    [
        ("49.00", "USD", 4900),
        ("0.01", "EUR", 1),
        ("99999.99", "GBP", 9999999),
        ("19.5", "usd", 1950),  # Stripe reports lower case
        ("500", "JPY", 500),
        ("500", "KRW", 500),
        ("5", "ISK", 500),  # whole units, sent as two-decimal
        ("1.25", "KWD", 1250),  # three-decimal, ends in 0
        (Decimal("10.10"), "USD", 1010),
        (7, "USD", 700),
    ],
)
def test_to_minor_and_back(price, currency, minor):
    assert to_minor(price, currency) == minor
    assert from_minor(minor, currency) == Decimal(str(price))


def test_from_minor_units():
    assert str(from_minor(4900, "USD")) == "49.00"
    assert str(from_minor(500, "JPY")) == "500"
    assert str(from_minor(1250, "KWD")) == "1.250"


@pytest.mark.parametrize(
    ("price", "currency"),
    [("49.50", "JPY"), ("1.005", "USD"), ("5.5", "ISK"), ("-1", "USD"), ("abc", "USD"), ("Infinity", "USD")],
)
def test_to_minor_refuses_inexact_amounts(price, currency):
    with pytest.raises(ValueError):
        to_minor(price, currency)


def test_to_minor_refuses_floats_and_bad_currency():
    with pytest.raises(TypeError):
        to_minor(19.99, "USD")
    with pytest.raises(TypeError):
        from_minor(True, "USD")
    with pytest.raises(ValueError):
        to_minor("1.00", "US")
