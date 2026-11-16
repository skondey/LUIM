"""Text rules for Branding_Field values and other short user text (Req 22.3).

Every text value is NFC-normalised before it is checked, its length is counted in Unicode code
points of the normalised text, and the normalised text is what gets stored. Control characters
are U+0000-U+001F and U+007F-U+009F. In a greeting, ``{name}`` is the only placeholder: any
other ``{...}`` sequence fails.
"""

from __future__ import annotations

import re
import unicodedata

NAME_PLACEHOLDER = "{name}"

# A "{" up to the next "}". "{{name}}" therefore matches "{{name}", which is not "{name}".
_BRACED = re.compile(r"\{[^}]*\}")

# Rule codes returned by ``text_problem`` (used as ``rule`` in 422 bodies).
RULE_CONTROL_CHARS = "control_characters"
RULE_TOO_SHORT = "too_short"
RULE_TOO_LONG = "too_long"
RULE_PLACEHOLDER = "placeholder"


def normalise(text: str) -> str:
    """``text`` in Unicode normalisation form C."""
    return unicodedata.normalize("NFC", text)


def code_points(text: str) -> int:
    """Length of ``text`` in code points after NFC normalisation."""
    return len(normalise(text))


def is_control_char(ch: str) -> bool:
    cp = ord(ch)
    return cp <= 0x1F or 0x7F <= cp <= 0x9F


def has_control_chars(text: str) -> bool:
    """True when ``text`` contains a character in U+0000-U+001F or U+007F-U+009F."""
    return any(is_control_char(ch) for ch in text)


def greeting_placeholders_ok(text: str) -> bool:
    """True when every ``{...}`` sequence in ``text`` is exactly ``{name}``."""
    return all(match.group(0) == NAME_PLACEHOLDER for match in _BRACED.finditer(text))


def text_problem(
    text: str,
    min_len: int,
    max_len: int,
    *,
    placeholders: bool = False,
) -> str | None:
    """The first rule ``text`` breaks, or ``None``. ``text`` is normalised here first.

    Order: control characters, then length, then placeholders. Callers that report every field
    failure still get one reason per field, which is what the 422 body lists (Req 22.2).
    """
    value = normalise(text)
    if has_control_chars(value):
        return RULE_CONTROL_CHARS
    length = len(value)
    if length < min_len:
        return RULE_TOO_SHORT
    if length > max_len:
        return RULE_TOO_LONG
    if placeholders and not greeting_placeholders_ok(value):
        return RULE_PLACEHOLDER
    return None
