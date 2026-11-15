"""Task 1.2: NFC, code points, control characters and greeting placeholders (Req 22.3)."""

from __future__ import annotations

import unicodedata

import pytest

from ddi_ai.branding import text as t

DECOMPOSED_E = "e\u0301"  # "e" + COMBINING ACUTE ACCENT, NFC "\u00e9"


def test_normalise_is_nfc() -> None:
    assert t.normalise(f"Caf{DECOMPOSED_E}") == "Caf\u00e9"
    assert t.normalise("\u212b") == "\u00c5"  # ANGSTROM SIGN -> LATIN CAPITAL A WITH RING
    assert t.normalise("plain") == "plain"


def test_code_points_count_after_nfc() -> None:
    assert t.code_points(DECOMPOSED_E * 3) == 3
    assert t.code_points("\U0001f600") == 1  # one astral code point, two UTF-16 units
    assert t.code_points("") == 0


@pytest.mark.parametrize("cp", [0x00, 0x09, 0x0A, 0x0D, 0x1F, 0x7F, 0x80, 0x85, 0x9F])
def test_control_characters_are_detected(cp: int) -> None:
    assert t.has_control_chars(f"a{chr(cp)}b")


@pytest.mark.parametrize("cp", [0x20, 0x7E, 0xA0, 0x200B, 0x2028, 0xFEFF])
def test_other_characters_are_not_control_characters(cp: int) -> None:
    assert not t.has_control_chars(f"a{chr(cp)}b")


def test_control_range_is_exactly_c0_del_and_c1() -> None:
    flagged = {cp for cp in range(0x0, 0x110) if t.is_control_char(chr(cp))}
    assert flagged == set(range(0x00, 0x20)) | set(range(0x7F, 0xA0))


@pytest.mark.parametrize(
    "greeting",
    ["", "Hello", "Good to see you, {name}", "{name}", "{name} and {name}", "Hi {name", "Hi name}"],
)
def test_greeting_placeholders_allowed(greeting: str) -> None:
    assert t.greeting_placeholders_ok(greeting)


@pytest.mark.parametrize(
    "greeting",
    ["Hi {user}", "{}", "{Name}", "{ name }", "{{name}}", "{name}{x}", "Hi {a{name}", "{0}"],
)
def test_greeting_placeholders_rejected(greeting: str) -> None:
    assert not t.greeting_placeholders_ok(greeting)


def test_text_problem_counts_normalised_code_points() -> None:
    # Five decomposed characters are 10 code points before NFC and 5 after.
    assert t.text_problem(DECOMPOSED_E * 5, 1, 5) is None
    assert t.text_problem(DECOMPOSED_E * 6, 1, 5) == t.RULE_TOO_LONG


def test_text_problem_rules() -> None:
    assert t.text_problem("", 1, 40) == t.RULE_TOO_SHORT
    assert t.text_problem("", 0, 40) is None
    assert t.text_problem("x" * 41, 0, 40) == t.RULE_TOO_LONG
    assert t.text_problem("x" * 40, 0, 40) is None
    assert t.text_problem("tab\there", 0, 40) == t.RULE_CONTROL_CHARS
    assert t.text_problem("Hi {user}", 0, 60, placeholders=True) == t.RULE_PLACEHOLDER
    assert t.text_problem("Hi {user}", 0, 60) is None  # braces are plain text in other fields
    assert t.text_problem("Hi {name}", 0, 60, placeholders=True) is None


def test_text_problem_reports_control_characters_before_length() -> None:
    assert t.text_problem("\x00" * 50, 0, 40) == t.RULE_CONTROL_CHARS


def test_normalise_is_idempotent_on_samples() -> None:
    for sample in ("Caf" + DECOMPOSED_E, "\u212b", "\u1e9b\u0323", "abc"):
        once = t.normalise(sample)
        assert t.normalise(once) == once
        assert unicodedata.is_normalized("NFC", once)
