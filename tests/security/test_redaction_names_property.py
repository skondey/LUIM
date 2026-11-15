"""Task 5.6: Property 44, Display_Name redaction (Req 24.9).

Display_Name and Milestone_Text values are generated as the Platform stores them: trimmed,
NFC-normalised, 1-120 code points without control characters, and here also free of ``"``, ``/``,
``=`` and ``:`` so the surrounding log formats stay unambiguous. They are logged under the keys of
the design (``display_name``, ``displayName``, ``milestone_text`` and their spellings) as free text
(``key=value``, ``key: value``, ``key="value"``, JSON, Python repr), as structured fields, nested
or in lists, and through the stdlib logging filter (message and ``extra`` attributes).

The oracle is the same record with the value replaced by the redaction marker, built by template
substitution. Comparing the whole output means no part of the value survives (an unquoted
``display_name=Ada Lovelace`` must not leave ``Lovelace`` behind) and nothing else changes.
"""

from __future__ import annotations

import json
import logging
import unicodedata
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.security.redactor import REDACTED, RedactingFilter, redact, redact_text

SLOW = [HealthCheck.too_slow, HealthCheck.filter_too_much]

TEXT_KEYS = [
    "display_name",
    "displayName",
    "DISPLAY_NAME",
    "display-name",
    "milestone_text",
    "milestoneText",
    "MILESTONE_TEXT",
]
ATTRIBUTE_KEYS = ["display_name", "displayName", "milestone_text", "milestoneText"]

NAME_CHARS = (
    list("AdaLovelceGrHopz09")
    + list(" -',.")
    + ["\u00e9", "\u00c5", "\u00df", "\u00f8", "\u00f1", "\u039b", "\u03bb", "\u5b66", "\u4e60", "\U0001f642"]
    + ["\u00a0", "\u3000", "\u0301"]
)
QUOTES = "\"'"


def _is_stored_form(value: str) -> bool:
    return (
        0 < len(value) <= 120
        and value == unicodedata.normalize("NFC", value)
        and value == value.strip()
        and not any(unicodedata.category(ch) == "Cc" for ch in value)
        and value[0] not in QUOTES
    )


names = (
    st.text(st.sampled_from(NAME_CHARS), min_size=1, max_size=120)
    .map(lambda s: unicodedata.normalize("NFC", s).strip())
    .filter(_is_stored_form)
)


def free_text(key: str, value: str, style: str) -> str:
    """One log line carrying ``value`` under ``key`` in the given style."""
    if style == "equals":
        return f"{key}={value}"
    if style == "colon":
        return f"{key}: {value}"
    if style == "quoted":
        return f'{key}="{value}"'
    if style == "json":
        return json.dumps({"event": "profile_saved", key: value})
    return str({"event": "profile_saved", key: value})  # Python repr


def expected_free_text(key: str, value: str, style: str) -> str:
    if style == "json":
        return json.dumps({"event": "profile_saved", key: REDACTED})
    if style == "repr":
        quote = repr(value)[0]  # repr picks '"' when the value holds "'"
        return "{'event': 'profile_saved', " + repr(key) + ": " + quote + REDACTED + quote + "}"
    return free_text(key, REDACTED, style)


STYLES = ["equals", "colon", "quoted", "json", "repr"]


# Feature: luim-rebrand-and-custom-branding, Property 44: Display_Name redaction
@settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
@given(key=st.sampled_from(TEXT_KEYS), value=names, style=st.sampled_from(STYLES))
def test_property_44_free_text_values_are_replaced(key: str, value: str, style: str) -> None:
    """**Validates: Requirements 24.9**"""
    text = f"profile saved {free_text(key, value, style)}\nrequest done"
    out = redact_text(text)
    assert out == f"profile saved {expected_free_text(key, value, style)}\nrequest done"
    assert redact_text(out) == out


# Feature: luim-rebrand-and-custom-branding, Property 44: Display_Name redaction
@settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
@given(
    keys=st.lists(st.sampled_from(TEXT_KEYS), min_size=3, max_size=3),
    values=st.lists(names, min_size=3, max_size=3),
)
def test_property_44_structured_values_are_replaced(keys: list[str], values: list[str]) -> None:
    """**Validates: Requirements 24.9**"""
    top, nested, listed = keys
    record: dict[str, Any] = {
        "event": "profile_saved",
        top: values[0],
        "user": {nested: values[1], "role": "learner"},
        "items": [{listed: values[2]}],
    }
    expected: dict[str, Any] = {
        "event": "profile_saved",
        top: REDACTED,
        "user": {nested: REDACTED, "role": "learner"},
        "items": [{listed: REDACTED}],
    }
    assert redact(record) == expected


# Feature: luim-rebrand-and-custom-branding, Property 44: Display_Name redaction
@settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
@given(
    message_key=st.sampled_from(TEXT_KEYS),
    attribute=st.sampled_from(ATTRIBUTE_KEYS),
    value=names,
    extra_value=names,
)
def test_property_44_logging_filter_replaces_values(
    message_key: str, attribute: str, value: str, extra_value: str
) -> None:
    """**Validates: Requirements 24.9**"""
    record = logging.LogRecord(
        "luim.test.names", logging.INFO, __file__, 1, "profile saved %s=%s\nrequest done", (message_key, value), None
    )
    setattr(record, attribute, extra_value)
    assert RedactingFilter().filter(record) is True
    assert record.getMessage() == f"profile saved {message_key}={REDACTED}\nrequest done"
    assert getattr(record, attribute) == REDACTED
