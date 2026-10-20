"""Password rule for sign-up, reset and change (Req 17.1).

A password is accepted only when it has 12 to 128 Unicode code points and every
code point is printable (``str.isprintable()``; the ASCII space counts as
printable, tabs, newlines, other control and format characters do not).

Pure: no I/O. The breached-password check (Req 17.2) lives in
:mod:`ddi_ai.accounts.breach` and runs only after this rule passes. Neither the
password nor anything derived from it appears in the returned problem.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "MAX_LENGTH",
    "MIN_LENGTH",
    "POLICY_MESSAGE",
    "PasswordProblem",
    "check",
    "is_valid",
]

MIN_LENGTH = 12
MAX_LENGTH = 128

# One message naming both rules, shown next to the password field (Req 5.7, 17.1).
POLICY_MESSAGE = (
    f"Password must be {MIN_LENGTH} to {MAX_LENGTH} characters long and use only "
    "printable characters (spaces are allowed)."
)


@dataclass(frozen=True, slots=True)
class PasswordProblem:
    """Why a password was refused. ``reason`` is ``"length"`` or ``"characters"``."""

    reason: str
    code: str = "password_policy"
    message: str = POLICY_MESSAGE


def check(password: object) -> PasswordProblem | None:
    """Return ``None`` when ``password`` meets the rule, else the problem.

    Length is counted in code points (``len`` of a ``str``). Non-string input is
    refused as a character problem.
    """
    if not isinstance(password, str):
        return PasswordProblem(reason="characters")
    if not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        return PasswordProblem(reason="length")
    if not password.isprintable():
        return PasswordProblem(reason="characters")
    return None


def is_valid(password: object) -> bool:
    """True when :func:`check` finds no problem."""
    return check(password) is None
