"""Property test for speaking-rate measurement and warning (task 16.4; Req 1.5, 1.6, 1.10).

A random section (narrated word count and spoken duration, either possibly zero)
is measured with ``speaking_rate`` and checked with ``rate_warning`` against a
random target rate (90-180 wpm) and tolerance (1-30 %).

The warning oracle is computed independently with ``decimal.Decimal`` on the
exact decimal value of each number, so a deviation exactly equal to the
tolerance is never a warning. Boundary cases are generated on purpose: the
measured rate is put exactly on ``target * (1 ± tol/100)`` or 0.1 wpm either side.

Positive spoken durations start at 10 ms: real section audio is never shorter,
and sub-normal floats would only exercise float underflow, not the formula.
"""

from __future__ import annotations

from decimal import Decimal, localcontext
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.pacing.formulas import (
    PacingWarning,
    deviation_pct,
    duration_gate,
    rate_warning,
    speaking_rate,
)

_SECTION_IDS = st.one_of(st.none(), st.from_regex(r"s[0-9]{1,3}", fullmatch=True))
_WORDS = st.one_of(st.just(0), st.integers(min_value=1, max_value=5_000))
_SPOKEN_S = st.one_of(
    st.just(0.0),
    st.floats(min_value=0.01, max_value=3_600.0, allow_nan=False, allow_infinity=False),
)
_TARGET = st.integers(min_value=90, max_value=180)
_TOL = st.one_of(
    st.integers(min_value=1, max_value=30),
    st.floats(min_value=1.0, max_value=30.0, allow_nan=False, allow_infinity=False),
)
_GATE_S = st.floats(min_value=0.0, max_value=7_200.0, allow_nan=False, allow_infinity=False)


def _dec(value: int | float) -> Decimal:
    """Exact decimal value as written (``0.1`` -> 0.1, not its binary approximation)."""
    return Decimal(value) if isinstance(value, int) else Decimal(repr(float(value)))


def _expect_warning(measured: float, target: int, tol: float) -> bool:
    """``|measured - target| / target * 100 > tol``, compared exactly (Req 1.6)."""
    with localcontext() as ctx:
        ctx.prec = 60
        return abs(_dec(measured) - _dec(target)) * 100 > _dec(tol) * _dec(target)


def _check_rate_deviation(warning: PacingWarning, measured: float, target: int, tol: float, section_id) -> None:
    assert warning.kind == "rate_deviation"
    assert warning.section_id == section_id
    assert warning.measured_wpm == measured
    assert warning.target_wpm == target
    assert warning.tolerance_pct == float(tol)
    assert warning.deviation_pct == round((measured - target) / target * 100, 1)
    # Req 1.6: the warning names the section, measured rate, target rate and deviation.
    msg = warning.message
    if section_id:
        assert section_id in msg
    assert f"{measured:.1f} wpm" in msg
    assert f"target {target} wpm" in msg
    assert f"{warning.deviation_pct:+.1f}%" in msg


# Feature: paid-access-security-and-assistant, Property 4: Speaking-rate measurement and warning
@settings(max_examples=200, deadline=None)
@given(
    words=_WORDS,
    spoken_s=_SPOKEN_S,
    target=_TARGET,
    tol=_TOL,
    section_id=_SECTION_IDS,
    gate_measured_s=_GATE_S,
    gate_target_s=_GATE_S,
)
def test_speaking_rate_measurement_and_warning(
    words, spoken_s, target, tol, section_id, gate_measured_s, gate_target_s
):
    """**Validates: Requirements 1.5, 1.6, 1.10**

    For any section with word count w >= 0 and spoken duration d >= 0, the
    recorded rate is round(w / (d/60), 1) when w > 0 and d > 0, and "not
    measurable" (with a warning) otherwise. A pacing warning is reported if and
    only if the deviation from the target is strictly greater than the
    tolerance, and it never changes any gate result.
    """
    gate_before = duration_gate(gate_measured_s, gate_target_s)

    rate = speaking_rate(words, spoken_s)
    warning = rate_warning(rate, target, tol, section_id=section_id)

    if words > 0 and spoken_s > 0:
        # Req 1.5: words per minute rounded to one decimal place.
        assert rate == round(words / (spoken_s / 60), 1)
        if _expect_warning(rate, target, tol):
            assert warning is not None
            _check_rate_deviation(warning, rate, target, tol, section_id)
        else:
            assert warning is None
    else:
        # Req 1.10: not measurable, always reported as a pacing warning.
        assert rate is None
        assert warning is not None
        assert warning.kind == "not_measurable"
        assert warning.section_id == section_id
        assert warning.measured_wpm is None
        assert warning.deviation_pct is None
        assert warning.target_wpm == target
        assert "not measurable" in warning.message

    # Req 1.6: a pacing warning never changes a gate result.
    assert duration_gate(gate_measured_s, gate_target_s) == gate_before
    if warning is not None:
        assert not any("gate" in key or key in {"passed", "failed"} for key in warning.to_dict())


@st.composite
def _boundary_cases(draw):
    """Measured rate exactly on target * (1 ± tol/100), or 0.1 wpm either side of it."""
    target = draw(_TARGET)
    tol_tenths = draw(st.integers(min_value=10, max_value=300))  # 1.0 % .. 30.0 %
    sign = draw(st.sampled_from([-1, 1]))
    nudge = draw(st.sampled_from([Fraction(0), Fraction(-1, 10), Fraction(1, 10)]))
    bound = Fraction(target) * (1000 + sign * tol_tenths) / 1000
    measured = float(bound + sign * nudge)  # nudge > 0 moves outside the band
    return measured, target, tol_tenths / 10, nudge


# Feature: paid-access-security-and-assistant, Property 4: Speaking-rate measurement and warning
@settings(max_examples=200, deadline=None)
@given(case=_boundary_cases())
def test_rate_warning_tolerance_boundary(case):
    """**Validates: Requirements 1.6**

    A deviation exactly equal to the tolerance gives no warning; 0.1 wpm past
    the bound gives one; 0.1 wpm inside it gives none.
    """
    measured, target, tol, outward = case  # outward > 0: past the bound; < 0: inside; 0: on it
    warning = rate_warning(measured, target, tol, section_id="s1")
    assert (warning is not None) == _expect_warning(measured, target, tol)
    if outward > 0:
        assert warning is not None
        _check_rate_deviation(warning, measured, target, tol, "s1")
    else:
        assert warning is None


@pytest.mark.parametrize(
    ("measured", "warns"),
    [(143.0, False), (117.0, False), (143.1, True), (116.9, True), (130.0, False)],
)
def test_rate_warning_examples_at_ten_percent(measured, warns):
    """130 wpm ± 10 %: 117.0 and 143.0 are on the bound (no warning)."""
    assert (rate_warning(measured, 130, 10, section_id="intro") is not None) is warns


def test_speaking_rate_examples():
    assert speaking_rate(130, 60.0) == 130.0
    assert speaking_rate(100, 45.0) == 133.3
    assert speaking_rate(0, 60.0) is None
    assert speaking_rate(120, 0.0) is None
    assert deviation_pct(143.0, 130) == 10.0
    assert deviation_pct(117.0, 130) == -10.0
