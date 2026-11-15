"""Display_Name rules and storage (luim task 4.1; Req 6.7, 20.2, 20.3, 20.8).

The Display_Name is stored in ``users.display_name_ct`` (AES-256-GCM under the ``profile``
data key, AAD ``users.display_name_ct.<user id>``), the column sign-up already writes
(design decision m). The same rules apply to sign-up and to ``PUT /api/me/display-name``:

* leading and trailing whitespace is trimmed and the text is NFC-normalised;
* the result is 1 to :data:`MAX_DISPLAY_NAME_CODE_POINTS` (80) code points long;
* it contains no control character (U+0000-U+001F, U+007F-U+009F).

The stored value is the normalised text. While a user has no stored Display_Name, the
Platform shows the local part of the email address (before the ``@``), unchanged except for
truncation to 80 code points, and never stores it (Req 20.3): :func:`fallback_display_name`.

Stores (``app.state.display_name_store``; wired by :func:`ddi_ai.api.wiring.startup`, tests
preset one):

* :class:`SqlDisplayNameStore` - the ``users`` row, encrypted with the platform Envelope.
* :class:`InMemoryDisplayNameStore` - the in-memory account store of the auth tests, with
  the same encryption.
"""

from __future__ import annotations

import unicodedata
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

MAX_DISPLAY_NAME_CODE_POINTS = 80

# Envelope categories (same values as ddi_ai.accounts.service.EMAIL_CATEGORY / PROFILE_CATEGORY).
EMAIL_CATEGORY = "email"
PROFILE_CATEGORY = "profile"

RULE_TOO_SHORT = "too_short"
RULE_TOO_LONG = "too_long"
RULE_CONTROL_CHARS = "control_characters"

MESSAGES = {
    RULE_TOO_SHORT: "Enter a display name.",
    RULE_TOO_LONG: f"The display name must be at most {MAX_DISPLAY_NAME_CODE_POINTS} characters.",
    RULE_CONTROL_CHARS: "The display name must not contain control characters.",
}


def _is_control(ch: str) -> bool:
    cp = ord(ch)
    return cp <= 0x1F or 0x7F <= cp <= 0x9F


def normalise_display_name(raw: str) -> str:
    """Trimmed, NFC-normalised text (trimmed again, since normalisation can expose whitespace)."""
    return unicodedata.normalize("NFC", raw.strip()).strip()


def display_name_problem(raw: object) -> str | None:
    """The rule ``raw`` breaks (``too_short``, ``too_long``, ``control_characters``) or ``None``."""
    if not isinstance(raw, str):
        return RULE_TOO_SHORT
    value = normalise_display_name(raw)
    if not value:
        return RULE_TOO_SHORT
    if any(_is_control(ch) for ch in value):
        return RULE_CONTROL_CHARS
    if len(value) > MAX_DISPLAY_NAME_CODE_POINTS:
        return RULE_TOO_LONG
    return None


def fallback_display_name(email: str | None) -> str:
    """The email local part, unchanged except truncation to 80 code points; ``""`` without an address."""
    if not email:
        return ""
    return email.split("@", 1)[0][:MAX_DISPLAY_NAME_CODE_POINTS]


class DisplayNameUnavailable(Exception):
    """The store or the profile data key could not be used; nothing was changed."""


@dataclass(frozen=True, slots=True)
class DisplayNameRecord:
    """The stored Display_Name (``None`` when unset) and the account's address (for the fallback)."""

    name: str | None
    email: str | None = None

    @property
    def stored(self) -> bool:
        return self.name is not None

    @property
    def display_name(self) -> str:
        return self.name if self.name is not None else fallback_display_name(self.email)


@runtime_checkable
class DisplayNameStore(Protocol):
    async def get(self, user_id: object) -> DisplayNameRecord:
        """The caller's record. Raises :class:`DisplayNameUnavailable` or ``LookupError`` (no account)."""
        ...

    async def set(self, user_id: object, name: str) -> None:
        """Store the already validated, normalised ``name``. Raises like :meth:`get`."""
        ...


def _uid(user_id: object) -> uuid.UUID:
    try:
        return user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
    except (TypeError, ValueError):
        raise LookupError("not a platform account id") from None


def _aad(column: str, uid: uuid.UUID) -> bytes:
    from ddi_ai.security.crypto import aad

    return aad("users", column, uid)


def _decrypt(envelope: Any, category: str, column: str, uid: uuid.UUID, ct: bytes | None) -> str | None:
    if ct is None:
        return None
    try:
        return str(envelope.decrypt_text(category, bytes(ct), _aad(column, uid)))
    except Exception as exc:  # noqa: BLE001 - key missing or ciphertext unreadable: no plaintext leaks
        raise DisplayNameUnavailable(type(exc).__name__) from None


def _encrypt(envelope: Any, name: str, uid: uuid.UUID) -> bytes:
    try:
        return bytes(envelope.encrypt(PROFILE_CATEGORY, name, _aad("display_name_ct", uid)))
    except Exception as exc:  # noqa: BLE001
        raise DisplayNameUnavailable(type(exc).__name__) from None


class InMemoryDisplayNameStore:
    """Over :class:`ddi_ai.accounts.service.InMemoryAccountStore` (``display_names`` holds ciphertext)."""

    def __init__(self, accounts: Any, envelope: Any) -> None:
        self.accounts = accounts
        self.envelope = envelope
        self.fail = False  # tests: simulate a database outage

    def _check(self) -> None:
        if self.fail:
            raise DisplayNameUnavailable("store unavailable")

    async def get(self, user_id: object) -> DisplayNameRecord:
        self._check()
        uid = _uid(user_id)
        account = self.accounts.accounts.get(uid)
        if account is None:
            raise LookupError("no such account")
        name = _decrypt(self.envelope, PROFILE_CATEGORY, "display_name_ct", uid, self.accounts.display_names.get(uid))
        email = _decrypt(self.envelope, EMAIL_CATEGORY, "email_ct", uid, account.email_ct)
        return DisplayNameRecord(name=name, email=email)

    async def set(self, user_id: object, name: str) -> None:
        self._check()
        uid = _uid(user_id)
        if uid not in self.accounts.accounts:
            raise LookupError("no such account")
        self.accounts.display_names[uid] = _encrypt(self.envelope, name, uid)


class SqlDisplayNameStore:
    """``users.display_name_ct`` and ``users.email_ct`` in PostgreSQL; one statement per call."""

    def __init__(self, sessionmaker: Callable[[], Any], envelope: Any) -> None:
        self._sessionmaker = sessionmaker
        self.envelope = envelope

    @staticmethod
    def _users() -> Any:
        from ddi_ai.db.tables import User

        return User.__table__

    async def get(self, user_id: object) -> DisplayNameRecord:
        from sqlalchemy import select

        uid = _uid(user_id)
        users = self._users()
        try:
            async with self._sessionmaker() as session:
                row = (
                    await session.execute(
                        select(users.c.display_name_ct, users.c.email_ct).where(users.c.id == uid)
                    )
                ).first()
        except Exception as exc:  # noqa: BLE001 - database unavailable
            raise DisplayNameUnavailable(type(exc).__name__) from None
        if row is None:
            raise LookupError("no such account")
        m = row._mapping
        return DisplayNameRecord(
            name=_decrypt(self.envelope, PROFILE_CATEGORY, "display_name_ct", uid, m["display_name_ct"]),
            email=_decrypt(self.envelope, EMAIL_CATEGORY, "email_ct", uid, m["email_ct"]),
        )

    async def set(self, user_id: object, name: str) -> None:
        from sqlalchemy import update

        uid = _uid(user_id)
        ciphertext = _encrypt(self.envelope, name, uid)
        users = self._users()
        try:
            async with self._sessionmaker() as session:
                result = await session.execute(
                    update(users).where(users.c.id == uid).values(display_name_ct=ciphertext)
                )
                await session.commit()
        except Exception as exc:  # noqa: BLE001
            raise DisplayNameUnavailable(type(exc).__name__) from None
        if not result.rowcount:
            raise LookupError("no such account")


__all__ = [
    "MAX_DISPLAY_NAME_CODE_POINTS",
    "MESSAGES",
    "RULE_CONTROL_CHARS",
    "RULE_TOO_LONG",
    "RULE_TOO_SHORT",
    "DisplayNameRecord",
    "DisplayNameStore",
    "DisplayNameUnavailable",
    "InMemoryDisplayNameStore",
    "SqlDisplayNameStore",
    "display_name_problem",
    "fallback_display_name",
    "normalise_display_name",
]
