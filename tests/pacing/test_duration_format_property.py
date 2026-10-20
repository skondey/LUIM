"""Property test for mm:ss duration formatting (task 16.7; Req 3.5).

Any whole number of seconds from 0 to 359,999 (99:59:59) formatted with
``format_mmss`` and parsed back with ``parse_mmss`` gives the same number.
"""

from __future__ import annotations

import re

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.pacing.formulas import MAX_MMSS_SECONDS, format_mmss, parse_mmss

_SHAPE = re.compile(r"\d{2,}:[0-5]\d")


# Feature: paid-access-security-and-assistant, Property 9: Duration formatting round trip
# **Validates: Requirements 3.5**
@settings(max_examples=200)
@given(seconds=st.integers(min_value=0, max_value=MAX_MMSS_SECONDS))
def test_format_parse_round_trip(seconds: int) -> None:
    text = format_mmss(seconds)
    assert _SHAPE.fullmatch(text), text
    assert parse_mmss(text) == seconds


def test_round_trip_bounds() -> None:
    assert MAX_MMSS_SECONDS == 359_999
    assert format_mmss(0) == "00:00"
    assert format_mmss(59) == "00:59"
    assert format_mmss(60) == "01:00"
    assert format_mmss(MAX_MMSS_SECONDS) == "5999:59"
    for seconds in (0, 59, 60, 3599, 3600, MAX_MMSS_SECONDS):
        assert parse_mmss(format_mmss(seconds)) == seconds
