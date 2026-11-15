"""Task 5.6: Property 26, text input validation for goals and names (design Part E).

The oracle below is written from the requirements, not from the code under test: trim
(``str.isspace`` at both ends), Unicode NFC, trim again, then count code points and look for
characters of Unicode category ``Cc`` (U+0000-U+001F, U+007F-U+009F). A value is accepted if and
only if it breaks no rule. When it breaks several, the reported rule must be one of them.

Three levels are checked:

* the pure rules ``milestone_text_problem`` / ``display_name_problem`` and their normalisers;
* :meth:`LearningService.set_goals` over the in-memory learning store and the platform
  Envelope: a valid submission stores the normalised values, an invalid one raises
  ``LearningInvalid`` naming every failing field and leaves the stored row untouched;
* ``PUT /api/me/display-name`` over the in-memory API stack of ``tests/api/branding_stack.py``:
  a valid name is stored and shown, an invalid one is a 422 naming the rule and the previously
  stored name is still shown.
"""

from __future__ import annotations

import asyncio
import unicodedata
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from ddi_ai.access.model import LEARNER, Subject
from ddi_ai.accounts.display_name import display_name_problem, normalise_display_name
from ddi_ai.billing.catalogue import CatalogueService, InMemoryCatalogueStore
from ddi_ai.branding.defaults import DefaultBranding, load_default_branding
from ddi_ai.branding.service import BrandingService
from ddi_ai.branding.store import InMemoryBrandingStore
from ddi_ai.learning.catalog import LearningCatalog
from ddi_ai.learning.service import (
    LearningInvalid,
    LearningService,
    milestone_text_problem,
    normalise_milestone_text,
    weekly_goal_problem,
)
from ddi_ai.learning.store import UNCHANGED, InMemoryLearningStore
from ddi_ai.security.crypto import Envelope, aad
from ddi_ai.storage.files import LocalFileStorage

KEK = "goals-names-property-kek-" + "k" * 32
T0 = datetime(2027, 1, 18, 11, 30, tzinfo=UTC)
MILESTONE_LIMIT = 120
DISPLAY_NAME_LIMIT = 80

TOO_SHORT = "too_short"
TOO_LONG = "too_long"
CONTROL = "control_characters"
NOT_WHOLE = "not_whole_number"
OUT_OF_RANGE = "out_of_range"

SLOW = [HealthCheck.too_slow, HealthCheck.data_too_large, HealthCheck.filter_too_much]

# ------------------------------------------------------------------ oracle


def oracle_trim(text: str) -> str:
    start, end = 0, len(text)
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return text[start:end]


def oracle_normalise(raw: str) -> str:
    return oracle_trim(unicodedata.normalize("NFC", oracle_trim(raw)))


def text_violations(raw: str, limit: int) -> set[str]:
    """Every rule ``raw`` breaks: empty after trim, control characters, over ``limit`` code points."""
    value = oracle_normalise(raw)
    if not value:
        return {TOO_SHORT}
    broken: set[str] = set()
    if any(unicodedata.category(ch) == "Cc" for ch in value):
        broken.add(CONTROL)
    if len(value) > limit:
        broken.add(TOO_LONG)
    return broken


def goal_violations(value: object) -> set[str]:
    """A Weekly_Goal is a whole number (a real ``int``, not ``bool``) from 1 to 7."""
    if type(value) is not int:
        return {NOT_WHOLE}
    return set() if 1 <= value <= 7 else {OUT_OF_RANGE}


# -------------------------------------------------------------- generators

# Letters include a combining acute, decomposable and NFC-changing characters (U+212B ANGSTROM SIGN
# becomes U+00C5), an astral emoji (one code point), CJK and a zero-width space (format, not control).
LETTERS = list("aAzZ09") + [
    "\u00e9", "e", "\u0301", "\u212b", "\u00c5", "\ufb01", "\u5b66", "\U0001f642", "\u200b", "-", "'",
]
# Whitespace trimmed at the ends; U+001F and U+0085 are whitespace and control characters at once.
SPACES = [" ", "\t", "\n", "\r", "\u00a0", "\u2003", "\u3000", "\u2028", "\x1f", "\x85"]
CONTROLS = ["\x00", "\x07", "\x1b", "\x7f", "\x9f"]
ALPHABET = LETTERS + SPACES + CONTROLS


def raw_texts(limit: int) -> st.SearchStrategy[str]:
    """Arbitrary text, text near the length limit, and decomposed text that NFC shortens."""
    pad = st.text(st.sampled_from(SPACES), max_size=3)
    arbitrary = st.text(st.sampled_from(ALPHABET), max_size=limit + 20)
    near_limit = st.integers(limit - 2, limit + 2).flatmap(
        lambda n: st.text(st.sampled_from(LETTERS), min_size=n, max_size=n)
    )
    decomposed = st.lists(
        st.sampled_from(["e\u0301", "a", "\u212b", "A\u030a"]), min_size=limit - 2, max_size=limit + 2
    ).map("".join)
    core = st.one_of(arbitrary, near_limit, decomposed)
    return st.builds(lambda before, text, after: before + text + after, pad, core, pad)


def valid_texts(limit: int) -> st.SearchStrategy[str]:
    """Already-normalised values that satisfy the rule (prior stored values)."""
    return (
        st.text(st.sampled_from(LETTERS + [" "]), min_size=1, max_size=min(limit, 30))
        .map(oracle_normalise)
        .filter(lambda s: not text_violations(s, limit))
    )


goal_values = st.one_of(
    st.integers(-3, 10),
    st.integers(),
    st.booleans(),
    st.floats(allow_nan=True, allow_infinity=True),
    st.none(),
    st.sampled_from(["", "3", "seven"]),
)


# ---------------------------------------------------------- pure rules


# Feature: luim-rebrand-and-custom-branding, Property 26: Text input validation for goals and names
@pytest.mark.parametrize(
    ("limit", "problem", "normalise"),
    [
        (MILESTONE_LIMIT, milestone_text_problem, normalise_milestone_text),
        (DISPLAY_NAME_LIMIT, display_name_problem, normalise_display_name),
    ],
    ids=["milestone_text", "display_name"],
)
@settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
@given(data=st.data())
def test_property_26_text_rules(limit: int, problem: Any, normalise: Any, data: st.DataObject) -> None:
    """**Validates: Requirements 10.7, 10.11, 20.2, 20.8**"""
    raw = data.draw(raw_texts(limit), label="raw")
    expected = text_violations(raw, limit)
    rule = problem(raw)
    if expected:
        assert rule in expected, (rule, expected)
    else:
        assert rule is None
        assert normalise(raw) == oracle_normalise(raw)


# Feature: luim-rebrand-and-custom-branding, Property 26: Text input validation for goals and names
@settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
@given(value=goal_values)
def test_property_26_weekly_goal_rule(value: object) -> None:
    """**Validates: Requirements 10.5, 10.6**"""
    expected = goal_violations(value)
    rule = weekly_goal_problem(value)
    assert (rule is None) if not expected else (rule in expected)


# ---------------------------------------------------------- set_goals


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def default(default_branding_tree: Any) -> DefaultBranding:
    return load_default_branding(default_branding_tree.default_file, default_branding_tree.asset_root)


# Feature: luim-rebrand-and-custom-branding, Property 26: Text input validation for goals and names
def test_property_26_set_goals_stores_iff_valid(default: DefaultBranding, tmp_path: Path) -> None:
    """**Validates: Requirements 10.5, 10.6, 10.7, 10.11**"""
    envelope = Envelope(KEK)
    envelope.create_data_key("profile")
    clock = Clock(T0)
    store = InMemoryLearningStore(clock=clock)
    service = LearningService(
        store,
        LearningCatalog(CatalogueService(InMemoryCatalogueStore()), LocalFileStorage(tmp_path / "storage"), icons={"default": "✧"}),
        envelope,
        branding=BrandingService(InMemoryBrandingStore(), default),
        clock=clock,
    )
    milestone_default = default.value("milestone_default")
    loop = asyncio.new_event_loop()

    def stored_text(uid: uuid.UUID) -> str | None:
        row = store.learner_goals.get(uid)
        if row is None or row.milestone_text_ct is None:
            return None
        return envelope.decrypt_text("profile", row.milestone_text_ct, aad("learner_goals", "milestone_text_ct", uid))

    @settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
    @given(
        prior_goal=st.one_of(st.none(), st.integers(1, 7)),
        prior_text=st.one_of(st.none(), valid_texts(MILESTONE_LIMIT)),
        goal=st.one_of(st.just(UNCHANGED), goal_values),
        text=st.one_of(st.just(UNCHANGED), raw_texts(MILESTONE_LIMIT)),
    )
    def check(prior_goal: int | None, prior_text: str | None, goal: Any, text: Any) -> None:
        assume(goal is not UNCHANGED or text is not UNCHANGED)
        uid = uuid.uuid4()
        subject = Subject(user_id=str(uid), role=LEARNER, email_verified=True)

        prior: dict[str, Any] = {}
        if prior_goal is not None:
            prior["weekly_goal"] = prior_goal
        if prior_text is not None:
            prior["milestone_text"] = prior_text
        if prior:
            loop.run_until_complete(service.set_goals(subject, **prior))
        before = store.learner_goals.get(uid)
        clock.now += timedelta(minutes=1)  # any write now changes updated_at

        failing: dict[str, set[str]] = {}
        if goal is not UNCHANGED and goal_violations(goal):
            failing["weekly_goal"] = goal_violations(goal)
        if text is not UNCHANGED and text_violations(text, MILESTONE_LIMIT):
            failing["milestone_text"] = text_violations(text, MILESTONE_LIMIT)

        call = service.set_goals(subject, weekly_goal=goal, milestone_text=text)
        if failing:
            with pytest.raises(LearningInvalid) as info:
                loop.run_until_complete(call)
            assert info.value.status == 422
            fields = info.value.body()["fields"]
            assert {f["name"] for f in fields} == set(failing)
            for f in fields:
                assert f["rule"] in failing[f["name"]], (f, failing)
            if "weekly_goal" in failing:
                assert "whole number from 1 to 7" in str(info.value)
            assert store.learner_goals.get(uid) == before  # nothing changed
            return

        result = loop.run_until_complete(call)
        want_goal = goal if goal is not UNCHANGED else prior_goal
        want_text = oracle_normalise(text) if text is not UNCHANGED else prior_text
        assert result == {
            "weekly_goal": want_goal if want_goal is not None else 7,
            "milestone_text": want_text if want_text is not None else milestone_default,
        }
        row = store.learner_goals[uid]
        assert row.weekly_goal == want_goal
        assert stored_text(uid) == want_text

    try:
        check()
    finally:
        loop.close()


# ---------------------------------------------------- PUT /api/me/display-name


# Feature: luim-rebrand-and-custom-branding, Property 26: Text input validation for goals and names
def test_property_26_display_name_stored_iff_valid(default_branding_tree: Any, tmp_path: Path) -> None:
    """**Validates: Requirements 20.2, 20.8**"""
    for module in ("argon2", "jwt", "pyotp"):
        pytest.importorskip(module, reason=f"{module} (requirements.txt) is required")
    from tests.api.branding_stack import build_branding_world

    world = build_branding_world(default_branding_tree, tmp_path / "storage")
    headers = world.bearer("ada")

    def put(value: str) -> Any:
        return world.client.put("/api/me/display-name", json={"display_name": value}, headers=headers)

    def shown() -> str:
        r = world.client.get("/api/me/shell", headers=headers)
        assert r.status_code == 200, r.text
        return r.json()["display_name"]

    @settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
    @given(prior=valid_texts(DISPLAY_NAME_LIMIT), raw=raw_texts(DISPLAY_NAME_LIMIT))
    def check(prior: str, raw: str) -> None:
        r = put(prior)
        assert r.status_code == 200, r.text
        assert r.json() == {"display_name": prior}

        expected = text_violations(raw, DISPLAY_NAME_LIMIT)
        r = put(raw)
        if expected:
            assert r.status_code == 422, r.text
            body = r.json()
            assert body["error"] == "invalid_input"
            [field] = body["fields"]
            assert field["name"] == "display_name" and field["rule"] in expected, (field, expected)
            assert shown() == prior  # the stored name is unchanged
        else:
            assert r.status_code == 200, r.text
            assert r.json() == {"display_name": oracle_normalise(raw)}
            assert shown() == oracle_normalise(raw)

    with world.client:
        check()
