"""Property test for the slide dwell formula and dwell failures (task 16.5).

Req 2.3: on-screen words are the whitespace-separated words of visible slide text
only (title, bullets, labels, burned-in captions, other visible text), never
speaker notes or narration.
Req 2.4 / 29.8: required dwell = max(min_slide_dwell_s, reading_s_per_word * n,
narration_s + 1); for a Visual, narration_s is the narration of all spanned beats.
Req 2.8: a slide is a pacing failure iff it is more than 100 ms short.

Expected values are built independently of the code under test: slide text is
assembled from known tokens, and the 100 ms boundary is decided on exact decimals.
"""

from __future__ import annotations

from fractions import Fraction

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.config.schema import PACE_PROFILES, PacingSection
from ddi_ai.pacing.formulas import SlideText, dwell_shortfall, onscreen_words, required_dwell
from ddi_ai.pacing.profile import resolve_pace

TOLERANCE = Fraction(1, 10)  # 100 ms


def _float(lo: float, hi: float) -> st.SearchStrategy[float]:
    return st.floats(min_value=lo, max_value=hi, allow_nan=False, allow_infinity=False)


def _exact(value: float) -> Fraction:
    return Fraction(repr(float(value)))


# ------------------------------------------------------------- generators

# A word: one or more characters none of which str.split() treats as whitespace.
_word_chars = st.characters(exclude_categories=("Z", "Cc", "Cs")).filter(lambda c: not c.isspace())
words = st.text(alphabet=_word_chars, min_size=1, max_size=8)
separators = st.text(alphabet=" \t\n\r\u00a0\u2003\u3000", min_size=1, max_size=3)
padding = st.text(alphabet=" \t\n", max_size=2)


@st.composite
def visible_text(draw: st.DrawFn) -> tuple[str, int]:
    """A text with a known word count (0 words gives "" or whitespace only)."""
    tokens = draw(st.lists(words, max_size=6))
    text = draw(padding)
    for i, token in enumerate(tokens):
        if i:
            text += draw(separators)
        text += token
    return text + draw(padding), len(tokens)


@st.composite
def slides(draw: st.DrawFn) -> tuple[SlideText, int]:
    title, total = draw(visible_text())
    groups: dict[str, list[str]] = {}
    for name in ("bullets", "labels", "captions", "other"):
        items = draw(st.lists(visible_text(), max_size=4))
        groups[name] = [text for text, _ in items]
        total += sum(count for _, count in items)
    # Not visible: arbitrary text that must never be counted.
    notes = draw(st.text(max_size=60))
    narration = draw(st.text(max_size=60))
    return SlideText(title=title, notes=notes, narration=narration, **groups), total


@st.composite
def paces(draw: st.DrawFn):
    """A ResolvedPace from a random preset, optionally overriding the dwell keys (Req 2.3 ranges)."""
    overrides = draw(
        st.fixed_dictionaries(
            {},
            optional={
                "min_slide_dwell_s": _float(1.0, 15.0),
                "reading_s_per_word": _float(0.0, 1.0),
            },
        )
    )
    profile = draw(st.sampled_from(PACE_PROFILES))
    return resolve_pace(PacingSection.model_validate({"profile": profile, "overrides": overrides}))


beat_narrations = st.lists(_float(0.0, 120.0), min_size=1, max_size=5)


# ----------------------------------------------------------------- tests


# Feature: paid-access-security-and-assistant, Property 7: Dwell formula and dwell failures
@settings(max_examples=200, deadline=None)
@given(slides(), paces(), beat_narrations)
def test_required_dwell_formula(slide_case, pace, beats):
    """**Validates: Requirements 2.3, 2.4, 29.8**

    On-screen words count only visible text; the required dwell is the largest of
    the minimum dwell, the reading allowance and the spanned narration plus 1 s.
    """
    slide, expected_words = slide_case
    n = onscreen_words(slide)
    assert n == expected_words

    narration_s = sum(beats)  # all consecutive beats the slide / Visual spans (Req 29.8)
    dwell = required_dwell(pace, n, narration_s)

    candidates = (pace.min_slide_dwell_s, pace.reading_s_per_word * n, narration_s + 1.0)
    assert dwell == max(candidates)
    assert all(dwell >= c for c in candidates)
    # The stored QA snapshot gives the same dwell as the live pace (Req 3.1).
    assert required_dwell(pace.to_dict(), n, narration_s) == dwell
    # Spanning more beats never shortens the dwell.
    assert all(dwell >= required_dwell(pace, n, b) for b in beats)


# Feature: paid-access-security-and-assistant, Property 7: Dwell formula and dwell failures
@settings(max_examples=200, deadline=None)
@given(
    paces(),
    st.integers(min_value=0, max_value=400),
    _float(0.0, 600.0),
    st.integers(min_value=-5_000, max_value=5_000),
)
def test_dwell_failure_iff_more_than_100ms_short(pace, n, narration_s, offset_ms):
    """**Validates: Requirements 2.4, 2.8**

    A measured on-screen time at least the required dwell minus 100 ms is never a
    failure; more than 100 ms short is a failure reporting the shortfall.
    """
    required = required_dwell(pace, n, narration_s)
    # Measured times are whole milliseconds around the required dwell, hitting the boundary.
    measured = max(0.0, round(required + offset_ms / 1000, 3))

    short = _exact(required) - _exact(measured)
    result = dwell_shortfall(required, measured)

    if short > TOLERANCE:
        assert result is not None
        assert abs(Fraction(result) - short) < Fraction(1, 10**9)
    else:
        assert result is None


# Feature: paid-access-security-and-assistant, Property 7: Dwell formula and dwell failures
@settings(max_examples=200, deadline=None)
@given(st.integers(min_value=0, max_value=1_000_000), st.integers(min_value=0, max_value=1_000_000))
def test_dwell_shortfall_boundary_in_milliseconds(required_ms, measured_ms):
    """**Validates: Requirements 2.8**

    On millisecond values the failure boundary is exact: 100 ms short passes,
    101 ms short fails.
    """
    result = dwell_shortfall(required_ms / 1000, measured_ms / 1000)
    if required_ms - measured_ms > 100:
        assert result is not None
        assert Fraction(result).limit_denominator(1000) == Fraction(required_ms - measured_ms, 1000)
    else:
        assert result is None


def test_dwell_shortfall_exactly_100ms_short_is_not_a_failure():
    # 1.3 - 1.2 is 0.10000000000000009 in binary floating point.
    assert dwell_shortfall(1.3, 1.2) is None
    assert dwell_shortfall(1.3, 1.199) is not None
