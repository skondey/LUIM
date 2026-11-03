"""Property test: Admin input validation and email search (paid-access task 11.4).

Requirements: 13.1, 13.3, 13.5.

* Credit adjustment: random reasons (any length, padding, non-strings), amounts
  (in and out of range, zero, booleans, floats, strings) and targets (existing,
  unknown id, not an id). Accepted iff the trimmed reason has 10-500
  characters, the amount is a non-zero whole number in -100,000..+100,000 and
  the target exists; otherwise :class:`AdminValidationError` names exactly the
  invalid fields and the ledger is unchanged.
* Entitlement grant: random scopes, reasons, targets and validity windows
  (aware in several offsets, naive, absent; start and end around "now").
  Accepted iff every field is valid (start aware or absent, end absent or aware
  and later than both the start and now); otherwise exactly the invalid fields
  are reported and no Entitlement is created.
* Email search: for random user sets and queries (an existing address with
  changed case and padding, partial addresses, random text, non-strings) the
  result is the one user whose normalised address equals the normalised query,
  else nothing, and its masked address is the first local character, ``***``
  and the full domain.
"""

# Feature: paid-access-security-and-assistant, Property 56: Admin input validation and email search

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from ddi_ai.access.model import Scope  # noqa: E402
from ddi_ai.accounts.service import ROLE_ADMIN  # noqa: E402
from ddi_ai.admin import AdminService, AdminValidationError, CapLimitsCache, InMemoryAdminStore  # noqa: E402
from ddi_ai.billing.caps import CapLimits  # noqa: E402
from tests.api.auth_stack import INDEX_KEY, AuthStack, Clock, build_auth_stack  # noqa: E402

NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
IP = "203.0.113.7"
ROOT_EMAIL = "root@admin.invalid"
LEARNER_EMAIL = "learner@example.com"
UNKNOWN_ID = uuid.UUID(int=0xDEAD)


def build(stack: AuthStack) -> tuple[AdminService, InMemoryAdminStore]:
    store = InMemoryAdminStore(accounts=stack.accounts, audit=stack.audit, clock=stack.clock)
    service = AdminService(
        store,
        auth=stack.service,
        accounts=stack.accounts,
        envelope=stack.service.envelope,
        caps=CapLimitsCache(CapLimits(gen_user=Decimal("10"), gen_platform=Decimal("500"))),
        index_key=INDEX_KEY,
        clock=stack.clock,
    )
    return service, store


# --- strategies -----------------------------------------------------------------------------

reason_chars = st.sampled_from("abcdefghij XYZ0123456789.,-")
reasons = st.one_of(
    st.text(alphabet=reason_chars, max_size=520),
    st.sampled_from(["a" * 9, "a" * 10, "a" * 500, "a" * 501, "   " + "b" * 10 + "   ", " " * 30, "", None, 42]),
)
amounts = st.one_of(
    st.integers(-150_000, 150_000),
    st.sampled_from([0, 1, -1, 100_000, -100_000, 100_001, -100_001, True, False, 1.0, 2.5, "10", None]),
)
targets = st.sampled_from(["known", "unknown", "garbage"])
scopes = st.one_of(
    st.sampled_from([Scope.course("course-a"), Scope.all_catalogue(), Scope.program_builder()]),
    st.just(Scope.course("c" * 255)),
    st.just(Scope.course("c" * 256)),
    st.sampled_from(["course", None, ("course", "course-a")]),
)
offsets = st.integers(-72, 72).map(lambda h: NOW + timedelta(hours=h))
zones = st.sampled_from([UTC, timezone(timedelta(hours=5, minutes=30)), timezone(timedelta(hours=-8))])
moments = st.one_of(
    st.none(),
    st.tuples(offsets, zones).map(lambda pair: pair[0].astimezone(pair[1])),
    offsets.map(lambda d: d.replace(tzinfo=None)),
)


def reason_ok(reason: object) -> bool:
    return isinstance(reason, str) and 10 <= len(reason.strip()) <= 500


def amount_ok(amount: object) -> bool:
    return isinstance(amount, int) and not isinstance(amount, bool) and amount != 0 and -100_000 <= amount <= 100_000


def scope_ok(scope: object) -> bool:
    return isinstance(scope, Scope) and (scope.ref is None or len(scope.ref) <= 255)


def window_problems(valid_from: datetime | None, valid_until: datetime | None) -> set[str]:
    problems: set[str] = set()
    start = NOW
    if valid_from is not None:
        if valid_from.tzinfo is None:
            problems.add("valid_from")
        else:
            start = valid_from
    if valid_until is not None and (valid_until.tzinfo is None or valid_until <= start or valid_until <= NOW):
        problems.add("valid_until")
    return problems


def resolve(kind: str, known: uuid.UUID) -> object:
    return {"known": known, "unknown": UNKNOWN_ID, "garbage": "not-a-user"}[kind]


async def setup() -> tuple[AuthStack, AdminService, InMemoryAdminStore, uuid.UUID, uuid.UUID]:
    stack = build_auth_stack(clock=Clock(NOW))
    admin, store = build(stack)
    root = stack.add_account(ROOT_EMAIL, ROLE_ADMIN)
    learner = stack.add_account(LEARNER_EMAIL, "student")
    return stack, admin, store, root, learner


# --- validation -----------------------------------------------------------------------------


@settings(max_examples=100, deadline=None)
@given(target=targets, amount=amounts, reason=reasons)
def test_credit_adjustment_is_accepted_iff_all_fields_are_valid(target: str, amount: Any, reason: Any) -> None:
    """**Validates: Requirements 13.1, 13.5**"""

    async def run() -> None:
        stack, admin, store, root, learner = await setup()
        expected = {
            *(() if target == "known" else ("user_id",)),
            *(() if amount_ok(amount) else ("amount",)),
            *(() if reason_ok(reason) else ("reason",)),
        }
        try:
            change = await admin.adjust_credits(root, resolve(target, learner), amount, reason=reason, ip=IP)
        except AdminValidationError as exc:
            assert expected, exc.problems
            assert set(exc.fields) == expected
            assert store.ledger.entries(learner) == [] and store.ledger.balance(learner) == 0
        else:
            assert not expected, expected
            assert change.balance == amount == store.ledger.balance(learner)
            assert len(store.ledger.entries(learner)) == 1

    asyncio.run(run())


@settings(max_examples=150, deadline=None)
@given(target=targets, scope=scopes, reason=reasons, valid_from=moments, valid_until=moments)
def test_entitlement_grant_is_accepted_iff_all_fields_are_valid(
    target: str, scope: Any, reason: Any, valid_from: datetime | None, valid_until: datetime | None
) -> None:
    """**Validates: Requirements 13.1, 13.5**"""

    async def run() -> None:
        stack, admin, store, root, learner = await setup()
        expected = {
            *(() if target == "known" else ("user_id",)),
            *(() if scope_ok(scope) else ("scope",)),
            *window_problems(valid_from, valid_until),
            *(() if reason_ok(reason) else ("reason",)),
        }
        try:
            record = await admin.grant_entitlement(
                root, resolve(target, learner), scope, reason=reason,
                valid_from=valid_from, valid_until=valid_until, ip=IP,
            )
        except AdminValidationError as exc:
            assert expected, exc.problems
            assert set(exc.fields) == expected
            assert store.entitlements.entitlements(learner) == []
        else:
            assert not expected, expected
            [stored] = store.entitlements.entitlements(learner)
            assert stored == record and record.scope == scope and record.source == "admin_grant"
            assert record.valid_from == (NOW if valid_from is None else valid_from)
            assert record.valid_until == valid_until

    asyncio.run(run())


# --- email search ---------------------------------------------------------------------------

locals_ = st.text(alphabet="abcxyzABCXYZ019._-", min_size=1, max_size=12)
domains = st.sampled_from(["example.com", "Example.ORG", "mail.test"])
emails = st.lists(
    st.tuples(locals_, domains).map(lambda p: f"{p[0]}@{p[1]}"),
    min_size=1, max_size=5, unique_by=lambda e: e.casefold(),
)
cases = st.sampled_from(["same", "upper", "lower", "swap"])
pads = st.sampled_from(["", " ", "\t", "  \n"])
queries = st.one_of(
    st.tuples(st.just("exact"), st.integers(0, 10), cases, pads, pads),
    st.tuples(st.just("partial"), st.integers(0, 10), st.sampled_from(["drop_last", "drop_first", "extra", "local"])),
    st.tuples(st.just("text"), st.text(alphabet="abcxyzAB@.019 ", max_size=20)),
    st.tuples(st.just("value"), st.sampled_from([None, 7, "", "   ", b"x@example.com"])),
)


def make_query(spec: tuple[Any, ...], addresses: list[str]) -> object:
    kind = spec[0]
    if kind == "exact":
        _, i, case, left, right = spec
        email = addresses[i % len(addresses)]
        email = {"same": email, "upper": email.upper(), "lower": email.lower(), "swap": email.swapcase()}[case]
        return f"{left}{email}{right}"
    if kind == "partial":
        _, i, how = spec
        email = addresses[i % len(addresses)]
        return {
            "drop_last": email[:-1], "drop_first": email[1:], "extra": email + "x", "local": email.split("@")[0],
        }[how]
    return spec[1]


def masked(email: str) -> str:
    local, _, domain = email.rpartition("@")
    return f"{local[0]}***@{domain}"


@settings(max_examples=100, deadline=None)
@given(addresses=emails, spec=queries)
def test_email_search_returns_only_the_exact_normalised_match(addresses: list[str], spec: tuple[Any, ...]) -> None:
    """**Validates: Requirements 13.3**"""

    async def run() -> None:
        stack = build_auth_stack(clock=Clock(NOW))
        admin, _store = build(stack)
        root = stack.add_account(ROOT_EMAIL, ROLE_ADMIN)
        users = {ROOT_EMAIL: root, **{email: stack.add_account(email, "student") for email in addresses}}
        query = make_query(spec, addresses)

        found = await admin.search_users_by_email(root, query, ip=IP)

        normalised = query.strip().casefold() if isinstance(query, str) else None
        expected = [email for email in users if normalised and email.casefold() == normalised]
        assert len(found) == len(expected) <= 1
        if expected:
            [email] = expected
            [view] = found
            assert view.id == users[email]
            # Addresses are stored normalised (trimmed, casefolded), so the mask shows
            # the stored form: "Abc@Example.ORG" is listed as "a***@example.org".
            stored = email.strip().casefold()
            assert view.masked_email == masked(stored)
            local, _, domain = stored.rpartition("@")
            assert view.masked_email.endswith("@" + domain) and view.masked_email[0] == local[0]

    asyncio.run(run())
