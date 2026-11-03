# Feature: paid-access-security-and-assistant, Property 18: Demo emphasis resolution and demo-share warning
"""Property 18: Demo emphasis resolution and demo-share warning (task 18.3).

*For any* ``demo_emphasis`` value, resolution yields the configured target for
``demo_heavy``, 0.35 for ``balanced``, 0 for ``off``, the number itself for
numbers in 0..0.95, and an error otherwise. *For any* measured share and
target, a warning is reported if and only if measured < target (unrounded).

**Validates: Requirements 30.1, 30.10**
"""

from __future__ import annotations

import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.visuals.demo_share import (
    BALANCED_DEMO_RATIO,
    DemoEmphasisError,
    demo_share_warning,
    resolve_demo_emphasis,
)

NAMES = ("demo_heavy", "balanced", "off")

targets = st.floats(min_value=0.0, max_value=0.95, allow_nan=False, allow_infinity=False)
in_range_numbers = st.one_of(targets, st.just(0))

out_of_range_numbers = st.one_of(
    st.floats(max_value=0.0, exclude_max=True).filter(lambda x: x < 0),  # -0.0 is a valid 0
    st.floats(min_value=0.95, exclude_min=True),
    st.just(math.nan),
    st.integers().filter(lambda n: n != 0),
)
other_strings = st.text(max_size=20).filter(lambda s: s.strip().lower() not in NAMES)
invalid_values = st.one_of(
    out_of_range_numbers,
    st.booleans(),
    other_strings,
    st.lists(st.integers(), max_size=2),
    st.dictionaries(st.text(max_size=3), st.integers(), max_size=2),
)


@settings(max_examples=100, deadline=None)
@given(target=targets, name=st.sampled_from((*NAMES, None)))
def test_named_emphasis_resolves_to_its_target(target, name):
    resolved = resolve_demo_emphasis(name, target)
    if name in ("demo_heavy", None):  # no value: demo_heavy
        assert resolved == target
    elif name == "balanced":
        assert resolved == BALANCED_DEMO_RATIO == 0.35
    else:
        assert resolved == 0.0


@settings(max_examples=100, deadline=None)
@given(value=in_range_numbers, target=targets)
def test_numeric_emphasis_in_range_resolves_to_itself(value, target):
    assert resolve_demo_emphasis(value, target) == float(value)


@settings(max_examples=100, deadline=None)
@given(value=invalid_values, target=targets)
def test_any_other_emphasis_is_an_error(value, target):
    with pytest.raises(DemoEmphasisError) as exc:
        resolve_demo_emphasis(value, target)
    assert any(p.startswith("demo_emphasis") for p in exc.value.problems)


@st.composite
def share_and_target(draw):
    target = draw(st.floats(min_value=0.0, max_value=0.95, allow_nan=False))
    near = st.sampled_from((target, math.nextafter(target, -math.inf), math.nextafter(target, math.inf)))
    measured = draw(st.one_of(st.floats(min_value=0.0, max_value=1.0, allow_nan=False), near))
    return max(0.0, min(1.0, measured)), target


@settings(max_examples=100, deadline=None)
@given(pair=share_and_target())
def test_warning_iff_measured_strictly_below_target(pair):
    measured, target = pair
    warning = demo_share_warning("s01e01", measured, target)
    assert (warning is not None) == (measured < target)
    if warning is not None:
        assert warning.measured == measured and warning.target == target  # unrounded
