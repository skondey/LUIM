"""Property test for the password rule (Req 17.1).

Candidates are built around the 12 and 128 code-point boundaries from a mix of
printable characters (including the ASCII space and non-ASCII letters) and
non-printable ones (controls, format characters, private use, unassigned and
non-space separators). The expected verdict is computed from Unicode
categories, independently of ``str.isprintable()`` used by the policy.
"""

from __future__ import annotations

import unicodedata
from dataclasses import fields

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.accounts.password_policy import (
    MAX_LENGTH,
    MIN_LENGTH,
    POLICY_MESSAGE,
    PasswordProblem,
    check,
    is_valid,
)

# Unicode categories Python treats as non-printable ("Other" and "Separator").
NON_PRINTABLE_CATEGORIES = ("Cc", "Cf", "Co", "Cn", "Zl", "Zp", "Zs")

printable_chars = st.one_of(
    st.just(" "),
    st.characters(min_codepoint=0x21, max_codepoint=0x7E),
    st.characters(exclude_categories=(*NON_PRINTABLE_CATEGORIES, "Cs")),
)
non_printable_chars = st.one_of(
    st.sampled_from(["\t", "\n", "\r", "\x00", "\x7f", "\u00a0", "\u200b", "\u2028", "\ufeff"]),
    st.characters(categories=NON_PRINTABLE_CATEGORIES).filter(lambda c: c != " "),
)
lengths = st.one_of(
    st.sampled_from([0, 1, MIN_LENGTH - 1, MIN_LENGTH, MIN_LENGTH + 1, MAX_LENGTH - 1, MAX_LENGTH, MAX_LENGTH + 1]),
    st.integers(min_value=0, max_value=MAX_LENGTH + 20),
)


@st.composite
def candidates(draw):
    size = draw(lengths)
    chars = draw(st.lists(printable_chars, min_size=size, max_size=size))
    if chars and draw(st.booleans()):
        # Replace a few positions with non-printable characters.
        for index in draw(st.lists(st.integers(0, size - 1), min_size=1, max_size=3)):
            chars[index] = draw(non_printable_chars)
    return "".join(chars)


def _printable(char: str) -> bool:
    return char == " " or unicodedata.category(char) not in (*NON_PRINTABLE_CATEGORIES, "Cs")


# Feature: paid-access-security-and-assistant, Property 32: Password rule
@settings(max_examples=200, deadline=None)
@given(candidates())
def test_password_rule_property(password):
    """**Validates: Requirements 17.1**"""
    length_ok = MIN_LENGTH <= len(password) <= MAX_LENGTH
    chars_ok = all(_printable(c) for c in password)

    problem = check(password)

    # Accepted iff 12-128 code points, all printable (spaces allowed).
    assert is_valid(password) == (length_ok and chars_ok)
    assert (problem is None) == (length_ok and chars_ok)
    if problem is not None:
        assert problem.reason == ("length" if not length_ok else "characters")
        assert problem.code == "password_policy"
        assert problem.message == POLICY_MESSAGE
        # The refusal never echoes the password: it is exactly the constant problem
        # for that reason. (A substring check would misfire on short passwords such
        # as "a" or "1", which occur in the fixed message text.)
        assert problem == PasswordProblem(reason=problem.reason)
        assert len(fields(problem)) == 3
