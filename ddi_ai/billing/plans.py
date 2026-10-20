"""Plan loading and minor-unit amount conversion (Req 8.1, 8.2, 8.3).

``billing.plans`` is kept as raw dicts in the config schema so that one bad entry
leaves only that Plan off the pricing page instead of stopping the Platform
(Req 8.1). :func:`load_plans` validates each entry against the Req 8.1 bounds for
its type and returns ``(valid, rejected)``; callers log the rejected entries.

Entry fields::

    id            required  1-64 of [A-Za-z0-9._-], starting with a letter or digit; unique
    type          required  course | subscription | credit_pack
    name          required  1-80 characters, not blank
    price         required  > 0 and <= 99,999.99, at most two decimal places
                            (whole units only for zero-decimal currencies, so the
                            charged amount equals the configured price, Req 8.3)
    currency      required  three-letter ISO 4217 code, upper case
    period_months subscription only, required: whole number 1-12
    credits       credit_pack (required) / subscription (optional): whole number 1-1,000,000
    course_slug   course only, required: one Catalogue course slug

A field that does not belong to the entry's type, or an unknown key, rejects the
entry: a misspelt or misplaced field would otherwise be silently ignored. Whether
``course_slug`` names an existing Catalogue course is checked by the caller that
has the database (checkout), not here.

:func:`to_minor` / :func:`from_minor` convert between the configured major-unit
price and the Payment_Provider's integer minor units (Stripe ``unit_amount``),
using the currency exponent table below. ``from_minor(to_minor(p, c), c) == p``
for every price :func:`load_plans` accepts.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

__all__ = [
    "PLAN_TYPES",
    "Plan",
    "PlanError",
    "PlanType",
    "from_minor",
    "load_plans",
    "minor_exponent",
    "price_places",
    "to_minor",
]

PlanType = Literal["course", "subscription", "credit_pack"]
# Same values as ddi_ai.db.tables.PLAN_TYPES (not imported to keep this module free of SQLAlchemy).
PLAN_TYPES: tuple[str, ...] = ("course", "subscription", "credit_pack")

NAME_MAX = 80
PRICE_MIN_EXCLUSIVE = Decimal("0")
PRICE_MAX = Decimal("99999.99")
PRICE_MAX_PLACES = 2
PERIOD_MONTHS_RANGE = (1, 12)
CREDITS_RANGE = (1, 1_000_000)

_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_SLUG_MAX = 255
_PRICE_TEXT_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?")  # ASCII digits only (\d matches other scripts)
_CURRENCY_RE = re.compile(r"[A-Z]{3}")

_COMMON_FIELDS = frozenset({"id", "type", "name", "price", "currency"})
# Optional fields allowed per type, and which of them are required.
_TYPE_FIELDS: dict[str, frozenset[str]] = {
    "course": frozenset({"course_slug"}),
    "subscription": frozenset({"period_months", "credits"}),
    "credit_pack": frozenset({"credits"}),
}
_TYPE_REQUIRED: dict[str, frozenset[str]] = {
    "course": frozenset({"course_slug"}),
    "subscription": frozenset({"period_months"}),
    "credit_pack": frozenset({"credits"}),
}
_ALL_FIELDS = _COMMON_FIELDS.union(*_TYPE_FIELDS.values())

# --- Currencies ---------------------------------------------------------------

# Circulating ISO 4217 currency codes. Fund codes (BOV, CHE, USN, ...), precious
# metals, SDR and the testing / no-currency codes (XTS, XXX) are left out: they
# cannot be charged. Codes in transition (ANG/XCG, SLL/SLE, ZWL/ZWG, BGN) are kept.
ISO_4217_CODES: frozenset[str] = frozenset(
    """
    AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL
    BSD BTN BWP BYN BZD CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP
    ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR
    IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL
    LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR
    NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD
    SHP SLE SLL SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH
    UGX USD UYU UZS VED VES VND VUV WST XAF XCD XCG XOF XPF YER ZAR ZMW ZWG ZWL
    """.split()
)

# Stripe zero-decimal currencies: the amount is sent in whole units (500 JPY -> 500).
ZERO_DECIMAL_CURRENCIES: frozenset[str] = frozenset(
    "BIF CLP DJF GNF JPY KMF KRW MGA PYG RWF VND VUV XAF XOF XPF".split()
)
# Stripe special cases: whole units only, but sent as two-decimal values ending in 00
# (5 ISK -> 500). Fractions cannot be charged.
WHOLE_UNIT_TWO_DECIMAL_CURRENCIES: frozenset[str] = frozenset({"ISK", "UGX"})
# Stripe three-decimal currencies: the amount is sent in thousandths and must end in 0,
# which holds for any price with at most two decimal places.
THREE_DECIMAL_CURRENCIES: frozenset[str] = frozenset({"BHD", "JOD", "KWD", "OMR", "TND"})


def _currency_code(currency: str) -> str:
    if not isinstance(currency, str) or not _CURRENCY_RE.fullmatch(currency.strip().upper()):
        raise ValueError(f"currency must be a three-letter code, got {currency!r}")
    return currency.strip().upper()


def minor_exponent(currency: str) -> int:
    """Power of ten between the major unit and the Payment_Provider's minor unit.

    Case-insensitive, since Stripe reports currencies in lower case.
    """
    code = _currency_code(currency)
    if code in ZERO_DECIMAL_CURRENCIES:
        return 0
    if code in THREE_DECIMAL_CURRENCIES:
        return 3
    return 2


def price_places(currency: str) -> int:
    """Most decimal places a price in ``currency`` can carry and still be charged exactly."""
    code = _currency_code(currency)
    if code in ZERO_DECIMAL_CURRENCIES or code in WHOLE_UNIT_TWO_DECIMAL_CURRENCIES:
        return 0
    return PRICE_MAX_PLACES


def _as_decimal(value: Decimal | str | int) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        # Floats are converted by load_plans from their text; here they would hide rounding.
        raise TypeError(f"amount must be a Decimal, str or int, got {type(value).__name__}")
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, str):
        try:
            number = Decimal(value.strip())
        except InvalidOperation:
            raise ValueError(f"amount {value!r} is not a number") from None
    else:
        raise TypeError(f"amount must be a Decimal, str or int, got {type(value).__name__}")
    if not number.is_finite():
        raise ValueError(f"amount {value!r} is not a finite number")
    return number


def _places(number: Decimal) -> int:
    """Decimal places actually used (trailing zeros don't count: 49.50 -> 1, 49.00 -> 0)."""
    if number == 0:
        return 0
    exponent = number.normalize().as_tuple().exponent
    assert isinstance(exponent, int)  # finite numbers only
    return max(0, -exponent)


def to_minor(price: Decimal | str | int, currency: str) -> int:
    """Major-unit ``price`` as the integer minor-unit amount sent to the Payment_Provider.

    Raises ``ValueError`` when the amount is negative or cannot be charged exactly in
    ``currency`` (e.g. ``"49.50"`` JPY or ``"1.005"`` USD); nothing is ever rounded.
    """
    number = _as_decimal(price)
    if number < 0:
        raise ValueError(f"amount {price!r} is negative")
    allowed = price_places(currency)
    if _places(number) > allowed:
        raise ValueError(
            f"amount {price!r} has more than {allowed} decimal place(s), "
            f"so it cannot be charged exactly in {_currency_code(currency)}"
        )
    return int(number.scaleb(minor_exponent(currency)))


def from_minor(amount: int, currency: str) -> Decimal:
    """Integer minor-unit ``amount`` back in major units (``4900, "USD" -> Decimal("49.00")``)."""
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise TypeError(f"minor-unit amount must be an int, got {type(amount).__name__}")
    return Decimal(amount).scaleb(-minor_exponent(currency))


# --- Plans --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Plan:
    """One valid Plan from configuration."""

    id: str
    type: PlanType
    name: str
    price: Decimal
    # The price text exactly as configured, for the pricing page (Req 8.2).
    price_text: str
    currency: str
    period_months: int | None = None
    credits: int | None = None
    course_slug: str | None = None

    @property
    def unit_amount(self) -> int:
        """Minor-unit amount for the Checkout Session (Req 8.3)."""
        return to_minor(self.price, self.currency)


@dataclass(frozen=True, slots=True)
class PlanError:
    """A ``billing.plans`` entry left off the pricing page, and why (Req 8.1)."""

    index: int
    plan_id: str | None
    reasons: tuple[str, ...]

    @property
    def message(self) -> str:
        label = f"billing.plans[{self.index}]" + (f" ({self.plan_id!r})" if self.plan_id else "")
        return f"{label} rejected: " + "; ".join(self.reasons)


def _price(value: Any, currency: str | None, reasons: list[str]) -> tuple[Decimal, str] | None:
    """The price as a Decimal plus its configured text, or ``None`` after recording why not."""
    if isinstance(value, bool) or value is None:
        reasons.append("price is required and must be a number")
        return None
    if isinstance(value, float):
        # YAML reads an unquoted 19.99 as a float; its shortest text is the configured number.
        if not math.isfinite(value):
            reasons.append(f"price {value!r} must be a finite number")
            return None
        text = repr(value)
    elif isinstance(value, int):
        text = str(value)
    elif isinstance(value, Decimal):
        if not value.is_finite():
            reasons.append(f"price {value!r} must be a finite number")
            return None
        text = format(value, "f")
    elif isinstance(value, str):
        text = value
    else:
        reasons.append(f"price must be a number, got {type(value).__name__}")
        return None
    if not _PRICE_TEXT_RE.fullmatch(text):
        reasons.append(f"price {text!r} must be a plain decimal number such as 19.00")
        return None
    number = Decimal(text)
    ok = True
    if number <= PRICE_MIN_EXCLUSIVE:
        reasons.append(f"price {text!r} must be greater than 0")
        ok = False
    if number > PRICE_MAX:
        reasons.append(f"price {text!r} must be at most 99999.99")
        ok = False
    written_places = len(text.partition(".")[2])
    if written_places > PRICE_MAX_PLACES:
        reasons.append(f"price {text!r} must have at most two decimal places")
        ok = False
    elif currency is not None and _places(number) > price_places(currency):
        reasons.append(f"price {text!r} must be a whole amount for {currency} (no minor units)")
        ok = False
    return (number, text) if ok else None


def _whole(entry: Mapping[str, Any], key: str, bounds: tuple[int, int], reasons: list[str]) -> int | None:
    value = entry.get(key)
    lo, hi = bounds
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        reasons.append(f"{key} must be a whole number from {lo:,} to {hi:,}, got {value!r}")
        return None
    return value


def _check_entry(index: int, entry: Any) -> Plan | PlanError:
    if not isinstance(entry, Mapping):
        return PlanError(index, None, (f"entry must be a mapping, got {type(entry).__name__}",))
    reasons: list[str] = []

    raw_id = entry.get("id")
    plan_id = raw_id if isinstance(raw_id, str) and raw_id else None
    if not isinstance(raw_id, str) or not _ID_RE.fullmatch(raw_id):
        reasons.append("id is required: 1-64 letters, digits, '.', '_' or '-', starting with a letter or digit")

    plan_type = entry.get("type")
    if plan_type not in PLAN_TYPES:
        reasons.append(f"type must be one of {', '.join(PLAN_TYPES)}, got {plan_type!r}")
        plan_type = None

    name = entry.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > NAME_MAX:
        reasons.append(f"name is required: 1-{NAME_MAX} characters, not blank")

    currency = entry.get("currency")
    if not isinstance(currency, str) or currency not in ISO_4217_CODES:
        reasons.append(f"currency must be a three-letter upper-case ISO 4217 code, got {currency!r}")
        currency = None

    price = _price(entry.get("price"), currency, reasons)

    unknown = sorted(str(k) for k in entry if k not in _ALL_FIELDS)
    if unknown:
        reasons.append(f"unknown field(s): {', '.join(unknown)}")

    period_months = credits = course_slug = None
    if plan_type is not None:
        allowed = _TYPE_FIELDS[plan_type]
        # An empty YAML value (``credits:``) reads as None and counts as absent.
        misplaced = sorted(
            str(k) for k, v in entry.items() if k in _ALL_FIELDS - _COMMON_FIELDS - allowed and v is not None
        )
        if misplaced:
            reasons.append(f"{', '.join(misplaced)} not allowed for type {plan_type}")
        for key in sorted(_TYPE_REQUIRED[plan_type]):
            if entry.get(key) is None:
                reasons.append(f"{key} is required for type {plan_type}")
        if plan_type == "subscription" and entry.get("period_months") is not None:
            period_months = _whole(entry, "period_months", PERIOD_MONTHS_RANGE, reasons)
        if "credits" in allowed and entry.get("credits") is not None:
            credits = _whole(entry, "credits", CREDITS_RANGE, reasons)
        if plan_type == "course" and entry.get("course_slug") is not None:
            slug = entry["course_slug"]
            if isinstance(slug, str) and len(slug) <= _SLUG_MAX and _SLUG_RE.fullmatch(slug):
                course_slug = slug
            else:
                reasons.append(f"course_slug must name exactly one Catalogue course by slug, got {slug!r}")

    if reasons:
        return PlanError(index, plan_id, tuple(reasons))
    assert plan_type is not None and currency is not None and price is not None  # narrowed above
    return Plan(
        id=raw_id,
        type=plan_type,
        name=name,
        price=price[0],
        price_text=price[1],
        currency=currency,
        period_months=period_months,
        credits=credits,
        course_slug=course_slug,
    )


def _entries(cfg: Any) -> Sequence[Any]:
    """``billing.plans`` from an AppConfig, a BillingSection or the raw list itself."""
    if cfg is None:
        return ()
    if hasattr(cfg, "billing"):
        cfg = cfg.billing
    if hasattr(cfg, "plans"):
        cfg = cfg.plans
    if cfg is None:  # not configured
        return ()
    if isinstance(cfg, (str, bytes, Mapping)) or not isinstance(cfg, Sequence):
        raise TypeError(f"billing.plans must be a list of entries, got {type(cfg).__name__}")
    return cfg


def load_plans(cfg: Any) -> tuple[list[Plan], list[PlanError]]:
    """Split ``billing.plans`` into valid Plans and rejected entries (Req 8.1).

    ``cfg`` may be the AppConfig, its BillingSection, or the raw entry list. Order
    is kept. Entries sharing an id are all rejected, since checkout looks Plans up
    by id. An empty ``valid`` list means the pricing page shows its
    "no plans are currently available" message (Req 8.2).
    """
    checked = [_check_entry(i, entry) for i, entry in enumerate(_entries(cfg))]

    seen: dict[str, int] = {}
    for item in checked:
        pid = item.id if isinstance(item, Plan) else item.plan_id
        if pid is not None:
            seen[pid] = seen.get(pid, 0) + 1

    valid: list[Plan] = []
    rejected: list[PlanError] = []
    for index, item in enumerate(checked):
        pid = item.id if isinstance(item, Plan) else item.plan_id
        duplicate = pid is not None and seen[pid] > 1
        if isinstance(item, Plan) and not duplicate:
            valid.append(item)
            continue
        if isinstance(item, Plan):
            rejected.append(PlanError(index, pid, (f"id {pid!r} is used by more than one plan",)))
        else:
            extra = (f"id {pid!r} is used by more than one plan",) if duplicate else ()
            rejected.append(PlanError(item.index, item.plan_id, item.reasons + extra))
    return valid, rejected
