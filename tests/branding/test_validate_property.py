"""Task 1.6: property tests for submission validation (design Part A, steps 1-5).

- Property 5: Invalid submissions are rejected atomically.
- Property 6: Org submissions ignore stored overrides.

The generators live in ``tests/branding/strategies.py``: a valid stored state, a submission of
valid entries, and injected invalid entries that each change one aspect of a valid value and
so break one known rule. The example tests of task 1.5 are in
``tests/branding/test_resolve_validate.py``.
"""

from __future__ import annotations

import copy
import dataclasses
import json
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.branding.contrast import NON_TEXT_MIN, TEXT_MIN, ratio, ratio_2dp
from ddi_ai.branding.resolve import pair_fields
from ddi_ai.branding.validate import LEVEL_ORG, LEVEL_USER, ValidationContext, validate_submission
from ddi_ai.security.errors import DEFAULT_MESSAGES, INVALID_INPUT
from tests.branding.strategies import (
    ASSETS,
    OTHER_USER_ID,
    USER_ID,
    SubmissionCase,
    stored_overrides,
    submission_cases,
)

SLOW = [HealthCheck.too_slow, HealthCheck.data_too_large, HealthCheck.filter_too_much]


def _snapshot(ctx: ValidationContext) -> Any:
    """Everything a rejected submission must leave unchanged."""
    org = None if ctx.org is None else (copy.deepcopy(dict(ctx.org.values)), tuple(ctx.org.locked_fields))
    override = None if ctx.override is None else copy.deepcopy(dict(ctx.override))
    return copy.deepcopy(dict(ctx.default)), org, override, dict(ASSETS)


# --------------------------------------------------------------------------- #
# Property 5
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 5: Invalid submissions are rejected atomically
@settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
@given(case=st.one_of(submission_cases(LEVEL_ORG), submission_cases(LEVEL_USER)))
def test_property_5_invalid_submissions_are_rejected_atomically(case: SubmissionCase) -> None:
    """**Validates: Requirements 21.1, 21.12, 22.1, 22.2, 22.3, 22.7, 22.11, 33.3**"""
    ctx = case.ctx
    before = _snapshot(ctx)
    submitted = copy.deepcopy(case.submission)

    result = validate_submission(case.level, case.submission, ctx)

    # Rejected, and nothing to save: stored settings, locks and Brand_Assets stay as they were.
    assert not result.ok
    assert dict(result.stored_values) == {}
    assert result.stored_locks == ()
    assert result.effective is None
    assert _snapshot(ctx) == before
    assert case.submission == submitted

    # Every failing field is named once, with the rule it breaks; valid entries are not named
    # (Req 22.2, 22.3, 21.12, 22.11).
    reported = [(p.name, p.rule) for p in result.problems]
    assert len({name for name, _ in reported}) == len(reported)
    assert dict(reported) == case.expected

    # Every failing Contrast_Pair whose colours are well-formed is reported (Req 22.7). The
    # would-be state is the same with the invalid entries left out, because a failing entry is
    # never applied; pairs computed from a malformed submitted colour are left out.
    bad_colours = case.bad_colour_fields
    clean = {name: value for name, value in case.submission.items() if name not in case.expected}
    reference = validate_submission(case.level, clean, ctx)
    assert reference.problems == (), reference.body()["fields"]
    assert list(result.pairs) == [p for p in reference.pairs if not pair_fields(p) & bad_colours]
    for pair in result.pairs:
        assert not pair.passes
        assert not pair_fields(pair) & bad_colours
        assert pair.required in (TEXT_MIN, NON_TEXT_MIN)
        assert pair.ratio == ratio(pair.foreground_colour, pair.background_colour)
        # Rounded down to two decimal places.
        assert pair.ratio_2dp == ratio_2dp(pair.ratio)
        assert pair.ratio_2dp - 1e-9 <= pair.ratio < pair.ratio_2dp + 0.01 + 1e-9
        assert abs(round(pair.ratio_2dp * 100) - pair.ratio_2dp * 100) < 1e-6
        assert pair.ratio_2dp <= pair.required
    if case.contrast:
        assert any(
            (p.foreground, p.background) == ("text", "background") and p.ratio_2dp == 1.0 for p in result.pairs
        )

    # The 422 body (design Part A step 5).
    body = result.body()
    assert set(body) == {"error", "message", "fields", "pairs"}
    assert body["error"] == INVALID_INPUT
    assert body["message"] == DEFAULT_MESSAGES[422]
    assert body["fields"] == [{"name": p.name, "rule": p.rule, "message": p.message} for p in result.problems]
    assert body["pairs"] == [
        {"foreground": p.foreground, "background": p.background, "ratio": p.ratio_2dp, "required": p.required}
        for p in result.pairs
    ]
    assert all(isinstance(item["message"], str) and item["message"] for item in body["fields"])
    json.dumps(body)  # serialisable as the response body


# --------------------------------------------------------------------------- #
# Property 6
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 6: Org submissions ignore stored overrides
@settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
@given(
    case=submission_cases(LEVEL_ORG, require_invalid=False),
    first=stored_overrides(biased=False),
    second=stored_overrides(biased=True),
    users=st.tuples(
        st.sampled_from((USER_ID, OTHER_USER_ID, None)),
        st.sampled_from((USER_ID, OTHER_USER_ID, None)),
    ),
)
def test_property_6_org_submissions_ignore_stored_overrides(
    case: SubmissionCase,
    first: dict[str, Any],
    second: dict[str, Any],
    users: tuple[str | None, str | None],
) -> None:
    """**Validates: Requirements 22.6**"""
    under_first = validate_submission(
        LEVEL_ORG, case.submission, dataclasses.replace(case.ctx, override=first, user_id=users[0])
    )
    under_second = validate_submission(
        LEVEL_ORG, case.submission, dataclasses.replace(case.ctx, override=second, user_id=users[1])
    )
    without = validate_submission(
        LEVEL_ORG, case.submission, dataclasses.replace(case.ctx, override=None, user_id=None)
    )

    for result in (under_second, without):
        # Same accept or reject outcome and the same reported failures.
        assert result.ok == under_first.ok
        assert result.problems == under_first.problems
        assert result.pairs == under_first.pairs
        assert result.body() == under_first.body()
        # An accepted submission saves the same values and locks.
        assert dict(result.stored_values) == dict(under_first.stored_values)
        assert result.stored_locks == under_first.stored_locks
        if under_first.ok:
            assert result.effective is not None and under_first.effective is not None
            assert dict(result.effective.values) == dict(under_first.effective.values)
            assert dict(result.effective.sources) == dict(under_first.effective.sources)

    # Injected invalid entries are reported the same way under every set of overrides.
    assert {p.name: p.rule for p in under_first.problems} == case.expected
