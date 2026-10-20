"""Property test for Plan validation and the charged amount (Req 8.1, 8.3).

Each ``billing.plans`` entry is built field by field. Every field is drawn either
from a pool of values inside the Req 8.1 bounds for the entry's type or, now and
then, from a pool of values that break them (bad price, currency, name, type,
missing / out-of-range / misplaced type-specific fields, unknown keys). The
generator records which fields it broke, so the expected outcome comes from the
construction, not from calling the validator. Ids are often drawn from a small
pool so that duplicate ids are common; every entry sharing an id is rejected.

Valid prices are generated as an integer number of cents (or whole units for
currencies Stripe charges in whole units) and then written in one of the
equivalent configured forms (``"19.5"``, ``"19.50"``, ``Decimal``, unquoted YAML
float, int). The expected Stripe ``unit_amount`` is computed from that integer
with the test's own currency table, then checked against the Checkout Session
parameters FakeStripe records and converted back to the configured price.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.billing.plans import from_minor, load_plans
from ddi_ai.billing.stripe_client import FakeStripe, checkout_params

PLAN_TYPES = ("course", "subscription", "credit_pack")

# Currency -> how Stripe takes the amount. Independent of plans.py's own tables.
TWO_DECIMAL = ("USD", "EUR", "GBP", "CAD", "INR", "CHF")  # cents
ZERO_DECIMAL = ("JPY", "KRW", "VND", "CLP", "XOF")  # whole units, sent as-is
WHOLE_UNIT_TWO_DECIMAL = ("ISK", "UGX")  # whole units, sent x100
THREE_DECIMAL = ("KWD", "BHD", "JOD", "OMR", "TND")  # cents, sent x10
WHOLE_ONLY = ZERO_DECIMAL + WHOLE_UNIT_TWO_DECIMAL
GOOD_CURRENCIES = TWO_DECIMAL + ZERO_DECIMAL + WHOLE_UNIT_TWO_DECIMAL + THREE_DECIMAL
BAD_CURRENCIES = ("usd", "Usd", "US", "USDD", "ABC", "XXX", "XTS", " USD", "", None, 840)

ID_POOL = ("p1", "p2", "p3")
BAD_NAMES = ("", "   ", "\t\n", "x" * 81, None, 5)
BAD_TYPES = ("lifetime", "Course", "credit-pack", "", None, 1)
BAD_MONTHS = (0, 13, -1, 24, 1.5, True, "3")
BAD_CREDITS = (0, 1_000_001, -3, 2.5, True, "10")
BAD_SLUGS = ("Docker Course", "Docker", "docker_", "-docker", "docker-", "docker--x", "dock/er", "", "a" * 256, ["docker"], 5)
UNKNOWN_KEYS = ("credit", "discount", "Price", "interval", "trial_days", "Currency")
# Fields each type may not carry (with a valid value of the other type).
MISPLACED = {
    "course": {"period_months": 1, "credits": 10},
    "subscription": {"course_slug": "docker"},
    "credit_pack": {"period_months": 1, "course_slug": "docker"},
}
NON_MAPPINGS = ("not-a-dict", None, ["id", "p1"], 42)

good_ids = st.one_of(
    st.sampled_from(ID_POOL),
    st.from_regex(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", fullmatch=True),
)
good_names = st.one_of(
    st.from_regex(r"[A-Za-z0-9][A-Za-z0-9 ._&()-]{0,79}", fullmatch=True),
    st.sampled_from(("x" * 80, "Café ☕ plan", "1")),
)
good_slugs = st.from_regex(r"[a-z0-9]+(?:-[a-z0-9]+)*", fullmatch=True).filter(lambda s: len(s) <= 255)


@dataclass(frozen=True)
class Case:
    entry: Any
    faults: tuple[str, ...]
    expected_price: Decimal | None = None  # major units, for valid entries
    expected_minor: int | None = None  # Stripe unit_amount, for valid entries

    @property
    def ok(self) -> bool:
        return not self.faults

    @property
    def raw_id(self) -> str | None:
        """The id duplicates are counted on: any non-empty string id."""
        value = self.entry.get("id") if isinstance(self.entry, dict) else None
        return value if isinstance(value, str) and value else None


def _minor(code: str, cents: int) -> int:
    """Expected Stripe ``unit_amount`` for a price of ``cents`` hundredths of a major unit."""
    if code in ZERO_DECIMAL:
        return cents // 100
    if code in THREE_DECIMAL:
        return cents * 10
    return cents  # two-decimal, and ISK/UGX (whole units sent x100)


def _bad_prices(draw: st.DrawFn, whole_only: bool) -> list[Any]:
    cents = draw(st.integers(1, 9_999_999), label="bad_price_cents")
    i, f = divmod(cents, 100)
    big_i, big_f = divmod(draw(st.integers(10_000_000, 10**10), label="big_cents"), 100)
    digit = draw(st.integers(1, 9), label="third_place")
    pool: list[Any] = [
        "0", "0.00", 0, 0.0, Decimal("0"),
        f"{big_i}.{big_f:02d}", "100000", "99999.991",
        f"{i}.{f:02d}{digit}",  # three decimal places
        "-1", "-0.50", "1e3", " 19.00", "19.00 ", "NaN", "Infinity", "1,000.00", "+5", ".5", "5.", "\u0661\u0662", "0x10",
        True, False, None, [], {"amount": 1}, float("nan"), float("inf"), -1.0, Decimal("NaN"), Decimal("-5"),
    ]
    if whole_only:  # minor units cannot be charged in these currencies
        units = draw(st.integers(1, 99_998), label="bad_units")
        pool += [f"{units}.5", f"{units}.50", f"{units}.05", Decimal(f"{units}.25"), units + 0.5]
    return pool


@st.composite
def plan_cases(draw: st.DrawFn, index: int, allow_faults: bool = True) -> Case:
    faults: list[str] = []

    def broken(field: str) -> bool:
        return allow_faults and draw(st.integers(0, 6), label=f"{field}_roll") == 0

    entry: dict[str, Any] = {}

    if broken("id"):
        faults.append("id")
        bad_ids = ("", None, 7, f"-p{index}", f"p {index}", f"p{index}" + "x" * 64, f"p{index}/x")
        entry["id"] = draw(st.sampled_from(bad_ids), label="bad_id")
    else:
        entry["id"] = draw(good_ids, label="id")

    if broken("type"):
        faults.append("type")
        entry["type"] = draw(st.sampled_from(BAD_TYPES), label="bad_type")
        plan_type = draw(st.sampled_from(PLAN_TYPES), label="fields_for_type")
    else:
        plan_type = draw(st.sampled_from(PLAN_TYPES), label="type")
        entry["type"] = plan_type

    if broken("name"):
        faults.append("name")
        entry["name"] = draw(st.sampled_from(BAD_NAMES), label="bad_name")
    else:
        entry["name"] = draw(good_names, label="name")

    code: str | None
    if broken("currency"):
        faults.append("currency")
        entry["currency"] = draw(st.sampled_from(BAD_CURRENCIES), label="bad_currency")
        code = None
    else:
        code = draw(st.sampled_from(GOOD_CURRENCIES), label="currency")
        entry["currency"] = code
    whole_only = code in WHOLE_ONLY

    expected_price: Decimal | None = None
    expected_minor: int | None = None
    if broken("price"):
        faults.append("price")
        entry["price"] = draw(st.sampled_from(_bad_prices(draw, whole_only)), label="bad_price")
    else:
        if whole_only:
            units = draw(st.integers(1, 99_999), label="units")
            cents = units * 100
            texts = [f"{units}", f"{units}.0", f"{units}.00"]
        else:
            cents = draw(st.integers(1, 9_999_999), label="cents")
            i, f = divmod(cents, 100)
            texts = [f"{i}.{f:02d}"]
            if f % 10 == 0:
                texts.append(f"{i}.{f // 10}")
            if f == 0:
                texts += [f"{i}", f"{i}.0"]
        text = draw(st.sampled_from(texts), label="price_text")
        forms = ["str", "decimal", "float"] + (["int"] if "." not in text else [])
        form = draw(st.sampled_from(forms), label="price_form")
        if form == "str":
            entry["price"] = text
        elif form == "decimal":
            entry["price"] = Decimal(text)
        elif form == "float":  # unquoted YAML number
            entry["price"] = float(text)
        else:
            entry["price"] = int(text)
        expected_price = Decimal(cents).scaleb(-2)
        if code is not None:
            expected_minor = _minor(code, cents)

    # Type-specific fields.
    if plan_type == "subscription":
        if broken("period_months"):
            faults.append("period_months")
            if draw(st.booleans(), label="months_missing"):
                if draw(st.booleans(), label="months_as_none"):
                    entry["period_months"] = None  # empty YAML value counts as absent
            else:
                entry["period_months"] = draw(st.sampled_from(BAD_MONTHS), label="bad_months")
        else:
            entry["period_months"] = draw(st.integers(1, 12), label="months")
        if broken("credits"):
            faults.append("credits")
            entry["credits"] = draw(st.sampled_from(BAD_CREDITS), label="bad_credits")
        else:
            optional = draw(st.sampled_from(("absent", "none", "value")), label="sub_credits")
            if optional == "none":
                entry["credits"] = None
            elif optional == "value":
                entry["credits"] = draw(st.integers(1, 1_000_000), label="credits")
    elif plan_type == "credit_pack":
        if broken("credits"):
            faults.append("credits")
            if draw(st.booleans(), label="credits_missing"):
                if draw(st.booleans(), label="credits_as_none"):
                    entry["credits"] = None
            else:
                entry["credits"] = draw(st.sampled_from(BAD_CREDITS), label="bad_credits")
        else:
            entry["credits"] = draw(st.integers(1, 1_000_000), label="credits")
    else:  # course
        if broken("course_slug"):
            faults.append("course_slug")
            if draw(st.booleans(), label="slug_missing"):
                if draw(st.booleans(), label="slug_as_none"):
                    entry["course_slug"] = None
            else:
                entry["course_slug"] = draw(st.sampled_from(BAD_SLUGS), label="bad_slug")
        else:
            entry["course_slug"] = draw(good_slugs, label="course_slug")

    # A field belonging to another type: rejected with a value, ignored as None.
    other = MISPLACED[plan_type]
    key = draw(st.sampled_from(sorted(other)), label="misplaced_key")
    if broken("misplaced"):
        faults.append("misplaced")
        entry[key] = other[key]
    elif draw(st.booleans(), label="misplaced_none"):
        entry[key] = None

    if broken("unknown"):
        faults.append("unknown")
        entry[draw(st.sampled_from(UNKNOWN_KEYS), label="unknown_key")] = 1

    return Case(entry, tuple(faults), expected_price, expected_minor)


@st.composite
def plan_lists(draw: st.DrawFn) -> list[Case]:
    n = draw(st.integers(1, 6), label="n")
    cases: list[Case] = []
    for i in range(n):
        if draw(st.integers(0, 14), label=f"non_mapping_roll{i}") == 0:
            cases.append(Case(draw(st.sampled_from(NON_MAPPINGS), label="non_mapping"), ("mapping",)))
        else:
            cases.append(draw(plan_cases(i), label=f"entry{i}"))
    return cases


# Feature: paid-access-security-and-assistant, Property 43: Plan validation and charged amount
@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(cases=plan_lists())
def test_load_plans_accepts_an_entry_iff_every_field_is_in_bounds(cases: list[Case]) -> None:
    """``load_plans`` offers an entry iff every field meets the Req 8.1 bounds for
    its type and no other entry shares its id; every other entry is rejected with
    at least one reason and is not among the Plans offered for checkout.

    **Validates: Requirements 8.1, 8.3**
    """
    ids = Counter(c.raw_id for c in cases if c.raw_id is not None)
    duplicate = [c.raw_id is not None and ids[c.raw_id] > 1 for c in cases]
    offered = [i for i, c in enumerate(cases) if c.ok and not duplicate[i]]

    valid, rejected = load_plans([c.entry for c in cases])

    assert [p.id for p in valid] == [cases[i].entry["id"] for i in offered], [c.faults for c in cases]
    assert [e.index for e in rejected] == [i for i in range(len(cases)) if i not in offered]
    for error in rejected:
        case = cases[error.index]
        assert error.plan_id == case.raw_id
        assert error.reasons and all(isinstance(r, str) and r for r in error.reasons)
        if duplicate[error.index]:
            assert any("more than one plan" in r for r in error.reasons)
    offered_ids = {p.id for p in valid}
    assert not any(e.plan_id in offered_ids for e in rejected if e.plan_id is not None)

    for plan, i in zip(valid, offered):
        case = cases[i]
        assert plan.type == case.entry["type"] and plan.currency == case.entry["currency"]
        assert plan.name == case.entry["name"]
        assert plan.price == case.expected_price
        assert plan.unit_amount == case.expected_minor


# Feature: paid-access-security-and-assistant, Property 43: Plan validation and charged amount
@settings(max_examples=300, deadline=None)
@given(
    case=plan_cases(0, allow_faults=False),
    purchase_id=st.uuids().map(str),
    user_id=st.uuids().map(str),
    customer_id=st.one_of(st.none(), st.from_regex(r"cus_[A-Za-z0-9]{8,14}", fullmatch=True)),
)
def test_checkout_charges_exactly_the_configured_price_and_currency(
    case: Case, purchase_id: str, user_id: str, customer_id: str | None
) -> None:
    """For any valid Plan, the Checkout Session sent to the Payment_Provider has
    one line item whose minor-unit amount converts back to exactly the configured
    price (zero-decimal, whole-unit and three-decimal currencies included) and
    whose currency is the configured one.

    **Validates: Requirements 8.1, 8.3**
    """
    (plan,), rejected = load_plans([case.entry])
    assert rejected == []

    stripe = FakeStripe()
    urls = {"success_url": "https://app.example.com/billing/success", "cancel_url": "https://app.example.com/pricing"}
    session = stripe.create_checkout(plan, purchase_id=purchase_id, user_id=user_id, customer_id=customer_id, **urls)
    params = stripe.sessions[session.id]
    assert params == checkout_params(plan, purchase_id=purchase_id, user_id=user_id, customer_id=customer_id, **urls)

    (item,) = params["line_items"]
    assert item["quantity"] == 1
    price_data = item["price_data"]
    amount = price_data["unit_amount"]
    assert type(amount) is int and amount > 0
    assert amount == case.expected_minor
    assert price_data["currency"] == case.entry["currency"].lower()
    # The charged amount converts back to exactly the price as configured.
    assert from_minor(amount, price_data["currency"]) == Decimal(plan.price_text) == case.expected_price

    if plan.type == "subscription":
        assert params["mode"] == "subscription"
        assert price_data["recurring"] == {"interval": "month", "interval_count": case.entry["period_months"]}
    else:
        assert params["mode"] == "payment" and "recurring" not in price_data
    assert params["metadata"] == {"purchase_id": purchase_id, "plan_id": plan.id, "user_id": user_id}
