"""TOTP MFA and recovery codes (task 7.9; Req 17.3, 17.4, 17.5, 17.9, 17.10).

TOTP (RFC 6238, ``pyotp``)
--------------------------
* 6 digits, 30 s step. A code is accepted for the current step *t* or one
  adjacent step (*t*-1, *t*+1), the same window as pyotp's ``valid_window=1``
  (:data:`VALID_WINDOW`), and only if that step is greater than the account's
  ``users.mfa_last_step``. Accepting a code advances ``mfa_last_step`` with one
  conditional UPDATE, so a code can never be accepted twice, even by two
  concurrent requests (Req 17.10).
* The secret is generated with ``pyotp.random_base32()`` (160 bits) and stored
  only as ``users.mfa_secret_ct``: AES-256-GCM under the ``mfa`` data key with
  AAD ``users.mfa_secret_ct.<user_id>`` (:mod:`ddi_ai.security.crypto`). A
  secret that does not decrypt fails closed with :class:`MfaUnavailable`.

Recovery codes (Req 17.5)
-------------------------
* Enrolment (and regeneration) issues :data:`RECOVERY_CODE_COUNT` (10) codes of
  10 characters from an unambiguous alphabet (~49 bits each), shown once as
  ``xxxxx-xxxxx``. Only argon2id hashes are stored (``mfa_recovery_codes``),
  hashed with the same argon2-cffi library as passwords (``ddi_ai.api.auth``).
* A used code is marked ``used_at`` with a conditional UPDATE (single use).
  Regeneration deletes every earlier code of the user in the same transaction.
* Input is normalised (case, spaces and hyphens ignored) before hashing/checking.

Sign-in challenge (Req 17.10)
-----------------------------
After a correct password for an account with MFA, the Auth_Service creates a
challenge (:meth:`MfaService.start_challenge`): a random id stored at Redis key
``mfa_chal:{id}`` for 5 minutes (:class:`RedisMfaChallengeStore`;
:class:`InMemoryMfaChallengeStore` with an injectable clock for tests). Invalid,
used and expired codes all raise :class:`MfaCodeInvalid` with one fixed message;
``MfaCodeInvalid.user_id`` lets the caller count the failure for lockout
(Req 17.6). A wrong code leaves the challenge in place until it expires; a
successful one deletes it.

Enrolment policy (Req 17.3, 17.9) and turning MFA off (Req 17.4)
----------------------------------------------------------------
:func:`mfa_required` is true for Admins and Authors (``lecturer``);
:func:`needs_enrolment` tells the sign-in flow to issue a restricted
``mfa_enrolment`` Session. :meth:`MfaService.disable` requires the current
password and a valid TOTP code (recovery codes are not accepted), clears the
secret and recovery codes and raises the ``mfa_disabled`` Security_Event via the
injected ``on_security_event`` callback. Audit entries are written by the
Auth_Service around these calls (task 7.13).

Nothing in this module logs a secret, code or hash. ``pyotp``, ``argon2``,
SQLAlchemy, Redis and the crypto module are imported lazily so the package stays
import-light (see ``ddi_ai.accounts.__init__``).
"""

from __future__ import annotations

import hmac
import json
import math
import secrets
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

if TYPE_CHECKING:  # pragma: no cover
    import redis

    from ddi_ai.security.crypto import Envelope

__all__ = [
    "CHALLENGE_KEY_PREFIX",
    "CHALLENGE_TTL_SECONDS",
    "MFA_CATEGORY",
    "MFA_REQUIRED_ROLES",
    "RECOVERY_CODE_COUNT",
    "SECURITY_EVENT_MFA_DISABLED",
    "TOTP_DIGITS",
    "TOTP_INTERVAL",
    "VALID_WINDOW",
    "Argon2Hasher",
    "Challenge",
    "Enrolment",
    "Hasher",
    "InMemoryMfaChallengeStore",
    "InMemoryMfaStore",
    "Issuer",
    "MfaAlreadyEnrolled",
    "MfaChallengeStore",
    "MfaCodeInvalid",
    "MfaCredentialsInvalid",
    "MfaError",
    "MfaNotEnrolled",
    "MfaService",
    "MfaState",
    "MfaStore",
    "MfaUnavailable",
    "RecoveryCodes",
    "RedisMfaChallengeStore",
    "SqlMfaStore",
    "StoredRecoveryCode",
    "default_issuer",
    "generate_recovery_codes",
    "match_totp",
    "mfa_required",
    "needs_enrolment",
    "new_totp_secret",
    "normalise_recovery_code",
    "normalise_totp",
    "provisioning_uri",
    "time_step",
    "totp_code",
]

MFA_CATEGORY = "mfa"  # Envelope data-key category for TOTP secrets
TOTP_INTERVAL = 30  # seconds per step (RFC 6238 default)
TOTP_DIGITS = 6
VALID_WINDOW = 1  # current step +/- 1, as pyotp's valid_window=1
RECOVERY_CODE_COUNT = 10
RECOVERY_CODE_LENGTH = 10
# No 0/1/i/l/o: easy to read back from paper.
RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
CHALLENGE_TTL_SECONDS = 300  # 5 minutes (Req 17.10)
CHALLENGE_KEY_PREFIX = "mfa_chal:"
MAX_CHALLENGE_ID_LENGTH = 128
MAX_CODE_INPUT_LENGTH = 64
# Admin and Author (stored as ``lecturer``) must enrol (Req 17.3).
MFA_REQUIRED_ROLES = frozenset({"admin", "lecturer"})
SECURITY_EVENT_MFA_DISABLED = "mfa_disabled"

Method = Literal["totp", "recovery"]
Clock = Callable[[], float]  # unix seconds
# Authenticator issuer: the Org_Branding Product_Name, read at each enrolment (Req 4.1).
Issuer = Callable[[], Awaitable[str]]
SecurityEventHook = Callable[[uuid.UUID, str], Awaitable[None]]

CODE_INVALID_MESSAGE = "The code is invalid or has expired."


# ==================================================================== errors


class MfaError(Exception):
    """Base class; ``code`` is the stable API error code."""

    code = "mfa_error"


class MfaCodeInvalid(MfaError):
    """Invalid, already used or expired code or challenge. One message for every cause.

    ``user_id`` is the account the attempt belongs to (None when the challenge
    is unknown or expired) so the caller can count it toward lockout.
    """

    code = "mfa_code_invalid"

    def __init__(self, user_id: uuid.UUID | None = None) -> None:
        super().__init__(CODE_INVALID_MESSAGE)
        self.user_id = user_id


class MfaCredentialsInvalid(MfaError):
    """Wrong current password when turning MFA off."""

    code = "invalid_credentials"

    def __init__(self) -> None:
        super().__init__("The password or code is incorrect.")


class MfaAlreadyEnrolled(MfaError):
    code = "mfa_already_enrolled"

    def __init__(self) -> None:
        super().__init__("MFA is already enabled for this account.")


class MfaNotEnrolled(MfaError):
    code = "mfa_not_enrolled"

    def __init__(self) -> None:
        super().__init__("MFA is not enabled (or enrolment was not started) for this account.")


class MfaUnavailable(RuntimeError):
    """A dependency is missing, a store is down or the secret does not decrypt. Fails closed."""


# ============================================================ pure helpers


def _pyotp() -> Any:
    try:
        import pyotp
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise MfaUnavailable("pyotp is not installed (see requirements.txt)") from exc
    return pyotp


def new_totp_secret() -> str:
    """A fresh base32 TOTP secret (32 chars, 160 bits)."""
    return str(_pyotp().random_base32(length=32))


def time_step(now: float) -> int:
    """RFC 6238 time step of unix time ``now``."""
    return math.floor(now / TOTP_INTERVAL)


def totp_code(secret: str, step: int) -> str:
    """The TOTP code of ``secret`` for time step ``step``."""
    return str(_pyotp().TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_INTERVAL).generate_otp(step))


def normalise_totp(code: object) -> str | None:
    """``code`` without whitespace if it is exactly 6 ASCII digits, else None."""
    if not isinstance(code, str) or len(code) > MAX_CODE_INPUT_LENGTH:
        return None
    c = "".join(code.split())
    return c if len(c) == TOTP_DIGITS and c.isascii() and c.isdigit() else None


def match_totp(secret: str, code: object, now: float, last_step: int | None) -> int | None:
    """Step to record if ``code`` is acceptable at ``now``, else None.

    Acceptable: equals the code of step *t*-1, *t* or *t*+1 (*t* = step of
    ``now``) and that step is greater than ``last_step``. If several steps
    match (a code collision), the highest is returned so it is recorded.
    """
    c = normalise_totp(code)
    if c is None:
        return None
    current = time_step(now)
    accepted: int | None = None
    for offset in range(-VALID_WINDOW, VALID_WINDOW + 1):
        step = current + offset
        if step < 0 or (last_step is not None and step <= last_step):
            continue
        if hmac.compare_digest(totp_code(secret, step), c):
            accepted = step
    return accepted


def provisioning_uri(secret: str, account_name: str, issuer: str) -> str:
    """``otpauth://totp/...`` URI for authenticator apps (QR code / manual entry).

    pyotp puts the issuer in the ``issuer`` parameter and as the label prefix, percent-encoding both.
    """
    totp = _pyotp().TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_INTERVAL)
    return str(totp.provisioning_uri(name=account_name, issuer_name=issuer))


async def default_issuer() -> str:
    """The Default_Branding Product_Name, the issuer when no Org_Branding value is wired (Req 4.1)."""
    from ddi_ai.branding.defaults import DEFAULT_FILE, document_fields, read_document

    doc, _ = read_document(DEFAULT_FILE)
    name = document_fields(doc, DEFAULT_FILE).get("product_name")
    if not isinstance(name, str) or not name.strip():
        raise MfaUnavailable("the Default_Branding Product_Name is not set")
    return name


def generate_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> list[str]:
    """``count`` distinct display codes ``xxxxx-xxxxx``."""
    codes: list[str] = []
    seen: set[str] = set()
    while len(codes) < count:
        raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_CODE_LENGTH))
        if raw not in seen:
            seen.add(raw)
            codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes


def normalise_recovery_code(code: object) -> str | None:
    """Lower-cased code without spaces or hyphens if well formed, else None."""
    if not isinstance(code, str) or len(code) > MAX_CODE_INPUT_LENGTH:
        return None
    c = "".join(ch for ch in code.lower() if not ch.isspace() and ch != "-")
    if len(c) != RECOVERY_CODE_LENGTH or any(ch not in RECOVERY_ALPHABET for ch in c):
        return None
    return c


def mfa_required(role: str | None) -> bool:
    """Admins and Authors must have MFA (Req 17.3)."""
    return role in MFA_REQUIRED_ROLES


def needs_enrolment(role: str | None, mfa_enabled: bool) -> bool:
    """True when sign-in must yield only a restricted ``mfa_enrolment`` Session (Req 17.9)."""
    return mfa_required(role) and not mfa_enabled


def _secret_aad(user_id: uuid.UUID) -> bytes:
    from ddi_ai.security.crypto import aad

    return aad("users", "mfa_secret_ct", user_id)


# ================================================================== hashing


class Hasher(Protocol):
    """Same interface as ``ddi_ai.api.auth.PasswordHasher`` (either can be injected)."""

    def hash(self, password: str) -> str: ...

    def verify(self, password_hash: str, password: str) -> bool: ...


class Argon2Hasher:
    """argon2id via argon2-cffi (library defaults unless ``params`` are given)."""

    def __init__(self, **params: Any) -> None:
        self._params = params
        self._impl: Any = None

    def _hasher(self) -> Any:
        if self._impl is None:
            try:
                from argon2 import PasswordHasher
            except ImportError as exc:  # pragma: no cover - depends on the environment
                raise MfaUnavailable("argon2-cffi is not installed (see requirements.txt)") from exc
            self._impl = PasswordHasher(**self._params)
        return self._impl

    def hash(self, password: str) -> str:
        return str(self._hasher().hash(password))

    def verify(self, password_hash: str, password: str) -> bool:
        hasher = self._hasher()
        from argon2 import exceptions

        try:
            return bool(hasher.verify(password_hash, password))
        except (exceptions.VerificationError, exceptions.InvalidHashError):
            return False


# =================================================================== models


@dataclass(frozen=True)
class MfaState:
    """MFA columns of a ``users`` row (plus the password hash for turning MFA off)."""

    password_hash: str = field(repr=False)
    secret_ct: bytes | None = field(repr=False)
    enabled: bool
    last_step: int | None


@dataclass(frozen=True)
class StoredRecoveryCode:
    id: uuid.UUID
    code_hash: str = field(repr=False)


@dataclass(frozen=True)
class Enrolment:
    """Shown to the user once to set up the authenticator; never stored in plaintext."""

    secret: str = field(repr=False)
    uri: str = field(repr=False)


@dataclass(frozen=True)
class RecoveryCodes:
    """Plaintext codes, shown once; only their hashes are stored."""

    batch_id: uuid.UUID
    codes: tuple[str, ...] = field(repr=False)


@dataclass(frozen=True)
class Challenge:
    id: str = field(repr=False)  # bearer value: whoever holds it may submit codes
    user_id: uuid.UUID
    expires_at: float  # unix seconds
    meta: Mapping[str, str] = field(default_factory=dict)  # e.g. device label for the Session


# =================================================================== stores


@runtime_checkable
class MfaStore(Protocol):
    """Persistence of the MFA columns and recovery codes. Every method is atomic."""

    async def get_state(self, user_id: uuid.UUID) -> MfaState | None: ...

    async def set_pending_secret(self, user_id: uuid.UUID, secret_ct: bytes) -> bool:
        """Store a not-yet-confirmed secret (clearing ``mfa_last_step``) unless MFA is enabled."""
        ...

    async def enable(
        self, user_id: uuid.UUID, *, step: int, code_hashes: list[str], batch_id: uuid.UUID, now: datetime
    ) -> bool:
        """Enable MFA with ``mfa_last_step = step`` and replace all recovery codes.

        False (and no change) unless MFA is disabled and a pending secret exists.
        """
        ...

    async def advance_step(self, user_id: uuid.UUID, step: int) -> bool:
        """Set ``mfa_last_step = step`` iff MFA is enabled and ``step`` > the stored step."""
        ...

    async def replace_recovery_codes(
        self, user_id: uuid.UUID, *, code_hashes: list[str], batch_id: uuid.UUID, now: datetime
    ) -> bool:
        """Delete every recovery code of the user and insert the new batch (MFA must be enabled)."""
        ...

    async def unused_recovery_codes(self, user_id: uuid.UUID) -> list[StoredRecoveryCode]: ...

    async def use_recovery_code(self, user_id: uuid.UUID, code_id: uuid.UUID, now: datetime) -> bool:
        """Mark the code used iff it belongs to the user and is unused (single use)."""
        ...

    async def disable(self, user_id: uuid.UUID) -> bool:
        """Clear secret, ``mfa_enabled`` and ``mfa_last_step`` and delete recovery codes (if enabled)."""
        ...


@dataclass
class _UserRow:
    password_hash: str
    secret_ct: bytes | None = None
    enabled: bool = False
    last_step: int | None = None


@dataclass
class _CodeRow:
    id: uuid.UUID
    user_id: uuid.UUID
    code_hash: str
    batch_id: uuid.UUID
    created_at: datetime
    used_at: datetime | None = None


class InMemoryMfaStore:
    """Dict-backed store for tests and DB-less development (single process only)."""

    def __init__(self) -> None:
        self.users: dict[uuid.UUID, _UserRow] = {}
        self.codes: dict[uuid.UUID, _CodeRow] = {}
        self._lock = threading.Lock()

    def add_user(self, user_id: uuid.UUID, password_hash: str) -> None:
        with self._lock:
            self.users[user_id] = _UserRow(password_hash=password_hash)

    def _replace_codes(self, user_id: uuid.UUID, hashes: list[str], batch_id: uuid.UUID, now: datetime) -> None:
        for cid in [cid for cid, row in self.codes.items() if row.user_id == user_id]:
            del self.codes[cid]
        for h in hashes:
            cid = uuid.uuid4()
            self.codes[cid] = _CodeRow(cid, user_id, h, batch_id, now)

    async def get_state(self, user_id: uuid.UUID) -> MfaState | None:
        with self._lock:
            u = self.users.get(user_id)
            if u is None:
                return None
            return MfaState(u.password_hash, u.secret_ct, u.enabled, u.last_step)

    async def set_pending_secret(self, user_id: uuid.UUID, secret_ct: bytes) -> bool:
        with self._lock:
            u = self.users.get(user_id)
            if u is None or u.enabled:
                return False
            u.secret_ct, u.last_step = secret_ct, None
            return True

    async def enable(
        self, user_id: uuid.UUID, *, step: int, code_hashes: list[str], batch_id: uuid.UUID, now: datetime
    ) -> bool:
        with self._lock:
            u = self.users.get(user_id)
            if u is None or u.enabled or u.secret_ct is None:
                return False
            u.enabled, u.last_step = True, step
            self._replace_codes(user_id, code_hashes, batch_id, now)
            return True

    async def advance_step(self, user_id: uuid.UUID, step: int) -> bool:
        with self._lock:
            u = self.users.get(user_id)
            if u is None or not u.enabled or (u.last_step is not None and step <= u.last_step):
                return False
            u.last_step = step
            return True

    async def replace_recovery_codes(
        self, user_id: uuid.UUID, *, code_hashes: list[str], batch_id: uuid.UUID, now: datetime
    ) -> bool:
        with self._lock:
            u = self.users.get(user_id)
            if u is None or not u.enabled:
                return False
            self._replace_codes(user_id, code_hashes, batch_id, now)
            return True

    async def unused_recovery_codes(self, user_id: uuid.UUID) -> list[StoredRecoveryCode]:
        with self._lock:
            return [
                StoredRecoveryCode(r.id, r.code_hash)
                for r in self.codes.values()
                if r.user_id == user_id and r.used_at is None
            ]

    async def use_recovery_code(self, user_id: uuid.UUID, code_id: uuid.UUID, now: datetime) -> bool:
        with self._lock:
            r = self.codes.get(code_id)
            if r is None or r.user_id != user_id or r.used_at is not None:
                return False
            r.used_at = now
            return True

    async def disable(self, user_id: uuid.UUID) -> bool:
        with self._lock:
            u = self.users.get(user_id)
            if u is None or not u.enabled:
                return False
            u.secret_ct, u.enabled, u.last_step = None, False, None
            self._replace_codes(user_id, [], uuid.uuid4(), datetime.now(UTC))
            return True


class SqlMfaStore:
    """Postgres ``users`` MFA columns and ``mfa_recovery_codes``; one transaction per call."""

    def __init__(self, sessionmaker: Callable[[], Any] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    @staticmethod
    def _tables() -> tuple[Any, Any]:
        from ddi_ai.db.tables import MfaRecoveryCode, User

        return User.__table__, MfaRecoveryCode.__table__

    @staticmethod
    async def _replace_codes(
        session: Any, codes: Any, user_id: uuid.UUID, hashes: list[str], batch_id: uuid.UUID, now: datetime
    ) -> None:
        from sqlalchemy import delete, insert

        await session.execute(delete(codes).where(codes.c.user_id == user_id))
        if hashes:
            await session.execute(
                insert(codes),
                [
                    {"id": uuid.uuid4(), "user_id": user_id, "code_hash": h, "batch_id": batch_id, "created_at": now}
                    for h in hashes
                ],
            )

    async def get_state(self, user_id: uuid.UUID) -> MfaState | None:
        from sqlalchemy import select

        users, _ = self._tables()
        stmt = select(
            users.c.password_hash, users.c.mfa_secret_ct, users.c.mfa_enabled, users.c.mfa_last_step
        ).where(users.c.id == user_id)
        async with self._maker()() as session:
            row = (await session.execute(stmt)).first()
        if row is None:
            return None
        secret_ct = None if row[1] is None else bytes(row[1])
        return MfaState(password_hash=row[0], secret_ct=secret_ct, enabled=bool(row[2]), last_step=row[3])

    async def set_pending_secret(self, user_id: uuid.UUID, secret_ct: bytes) -> bool:
        from sqlalchemy import update

        users, _ = self._tables()
        stmt = (
            update(users)
            .where(users.c.id == user_id, users.c.mfa_enabled.is_(False))
            .values(mfa_secret_ct=secret_ct, mfa_last_step=None)
            .returning(users.c.id)
        )
        async with self._maker()() as session:
            row = (await session.execute(stmt)).first()
            await session.commit()
        return row is not None

    async def enable(
        self, user_id: uuid.UUID, *, step: int, code_hashes: list[str], batch_id: uuid.UUID, now: datetime
    ) -> bool:
        from sqlalchemy import update

        users, codes = self._tables()
        stmt = (
            update(users)
            .where(users.c.id == user_id, users.c.mfa_enabled.is_(False), users.c.mfa_secret_ct.is_not(None))
            .values(mfa_enabled=True, mfa_last_step=step)
            .returning(users.c.id)
        )
        async with self._maker()() as session:
            if (await session.execute(stmt)).first() is None:
                await session.rollback()
                return False
            await self._replace_codes(session, codes, user_id, code_hashes, batch_id, now)
            await session.commit()
        return True

    async def advance_step(self, user_id: uuid.UUID, step: int) -> bool:
        from sqlalchemy import or_, update

        users, _ = self._tables()
        stmt = (
            update(users)
            .where(
                users.c.id == user_id,
                users.c.mfa_enabled.is_(True),
                or_(users.c.mfa_last_step.is_(None), users.c.mfa_last_step < step),
            )
            .values(mfa_last_step=step)
            .returning(users.c.id)
        )
        async with self._maker()() as session:
            row = (await session.execute(stmt)).first()
            await session.commit()
        return row is not None

    async def replace_recovery_codes(
        self, user_id: uuid.UUID, *, code_hashes: list[str], batch_id: uuid.UUID, now: datetime
    ) -> bool:
        from sqlalchemy import select

        users, codes = self._tables()
        lock = select(users.c.id).where(users.c.id == user_id, users.c.mfa_enabled.is_(True)).with_for_update()
        async with self._maker()() as session:
            if (await session.execute(lock)).first() is None:
                await session.rollback()
                return False
            await self._replace_codes(session, codes, user_id, code_hashes, batch_id, now)
            await session.commit()
        return True

    async def unused_recovery_codes(self, user_id: uuid.UUID) -> list[StoredRecoveryCode]:
        from sqlalchemy import select

        _, codes = self._tables()
        stmt = select(codes.c.id, codes.c.code_hash).where(codes.c.user_id == user_id, codes.c.used_at.is_(None))
        async with self._maker()() as session:
            rows = (await session.execute(stmt)).all()
        return [StoredRecoveryCode(r[0], r[1]) for r in rows]

    async def use_recovery_code(self, user_id: uuid.UUID, code_id: uuid.UUID, now: datetime) -> bool:
        from sqlalchemy import update

        _, codes = self._tables()
        stmt = (
            update(codes)
            .where(codes.c.id == code_id, codes.c.user_id == user_id, codes.c.used_at.is_(None))
            .values(used_at=now)
            .returning(codes.c.id)
        )
        async with self._maker()() as session:
            row = (await session.execute(stmt)).first()
            await session.commit()
        return row is not None

    async def disable(self, user_id: uuid.UUID) -> bool:
        from sqlalchemy import delete, update

        users, codes = self._tables()
        stmt = (
            update(users)
            .where(users.c.id == user_id, users.c.mfa_enabled.is_(True))
            .values(mfa_secret_ct=None, mfa_enabled=False, mfa_last_step=None)
            .returning(users.c.id)
        )
        async with self._maker()() as session:
            if (await session.execute(stmt)).first() is None:
                await session.rollback()
                return False
            await session.execute(delete(codes).where(codes.c.user_id == user_id))
            await session.commit()
        return True


# ========================================================= challenge stores


@runtime_checkable
class MfaChallengeStore(Protocol):
    def create(self, user_id: uuid.UUID, ttl: float, meta: Mapping[str, str] | None = None) -> Challenge: ...

    def get(self, challenge_id: object) -> Challenge | None:
        """The live challenge, without changing it; None if unknown or expired."""
        ...

    def consume(self, challenge_id: object) -> Challenge | None:
        """Delete and return the live challenge (only one caller gets it)."""
        ...


def _new_challenge_id() -> str:
    return secrets.token_urlsafe(32)


def _valid_id(challenge_id: object) -> bool:
    return isinstance(challenge_id, str) and 0 < len(challenge_id) <= MAX_CHALLENGE_ID_LENGTH


def _check_ttl(ttl: float) -> None:
    if not isinstance(ttl, (int, float)) or isinstance(ttl, bool) or not math.isfinite(ttl) or ttl <= 0:
        raise ValueError("ttl must be a positive number of seconds")


class InMemoryMfaChallengeStore:
    """Process-local challenges; a challenge is live while ``clock() < expires_at``."""

    def __init__(self, clock: Clock = time.time) -> None:
        self.clock = clock
        self._items: dict[str, Challenge] = {}
        self._lock = threading.Lock()

    def create(self, user_id: uuid.UUID, ttl: float, meta: Mapping[str, str] | None = None) -> Challenge:
        _check_ttl(ttl)
        with self._lock:
            now = self.clock()
            for cid in [cid for cid, c in self._items.items() if now >= c.expires_at]:
                del self._items[cid]
            ch = Challenge(_new_challenge_id(), user_id, now + ttl, dict(meta or {}))
            self._items[ch.id] = ch
            return ch

    def _live(self, challenge_id: object, *, pop: bool) -> Challenge | None:
        if not _valid_id(challenge_id):
            return None
        assert isinstance(challenge_id, str)
        with self._lock:
            ch = self._items.get(challenge_id)
            if ch is None:
                return None
            if self.clock() >= ch.expires_at:
                del self._items[challenge_id]
                return None
            if pop:
                del self._items[challenge_id]
            return ch

    def get(self, challenge_id: object) -> Challenge | None:
        return self._live(challenge_id, pop=False)

    def consume(self, challenge_id: object) -> Challenge | None:
        return self._live(challenge_id, pop=True)


class RedisMfaChallengeStore:
    """Challenges at ``mfa_chal:{id}`` with a Redis TTL (shared by all API workers).

    Uses the synchronous ``redis`` client like ``ddi_ai.security.ratelimit``.
    ``consume`` is ``GETDEL`` (Redis >= 6.2), so only one request completes a
    challenge. Redis errors raise :class:`MfaUnavailable`.
    """

    def __init__(
        self,
        client: redis.Redis | None = None,
        *,
        url: str | None = None,
        key_prefix: str = CHALLENGE_KEY_PREFIX,
        clock: Clock = time.time,
        socket_timeout: float = 2.0,
    ) -> None:
        if (client is None) == (url is None):
            raise ValueError("pass exactly one of client or url")
        if not key_prefix:
            raise ValueError("key_prefix must not be empty")
        if client is None:
            import redis as redis_lib

            client = redis_lib.Redis.from_url(url, socket_timeout=socket_timeout, socket_connect_timeout=socket_timeout)
        self.client = client
        self.key_prefix = key_prefix
        self.clock = clock

    def key(self, challenge_id: str) -> str:
        return f"{self.key_prefix}{challenge_id}"

    def _errors(self) -> tuple[type[BaseException], ...]:
        from redis.exceptions import RedisError

        return (RedisError, OSError)

    def create(self, user_id: uuid.UUID, ttl: float, meta: Mapping[str, str] | None = None) -> Challenge:
        _check_ttl(ttl)
        ch = Challenge(_new_challenge_id(), user_id, self.clock() + ttl, dict(meta or {}))
        value = json.dumps({"user_id": str(user_id), "expires_at": ch.expires_at, "meta": dict(ch.meta)})
        try:
            ok = self.client.set(self.key(ch.id), value, px=max(1, round(ttl * 1000)), nx=True)
        except self._errors() as exc:
            raise MfaUnavailable(f"MFA challenge store unavailable ({type(exc).__name__})") from exc
        if not ok:  # 256-bit id collision: practically impossible
            raise MfaUnavailable("MFA challenge could not be created")
        return ch

    @staticmethod
    def _decode(challenge_id: str, raw: Any) -> Challenge | None:
        if raw is None:
            return None
        try:
            data = json.loads(raw)
            return Challenge(
                challenge_id, uuid.UUID(data["user_id"]), float(data["expires_at"]), dict(data.get("meta") or {})
            )
        except (ValueError, KeyError, TypeError):
            return None

    def get(self, challenge_id: object) -> Challenge | None:
        if not _valid_id(challenge_id):
            return None
        assert isinstance(challenge_id, str)
        try:
            raw = self.client.get(self.key(challenge_id))
        except self._errors() as exc:
            raise MfaUnavailable(f"MFA challenge store unavailable ({type(exc).__name__})") from exc
        return self._decode(challenge_id, raw)

    def consume(self, challenge_id: object) -> Challenge | None:
        if not _valid_id(challenge_id):
            return None
        assert isinstance(challenge_id, str)
        try:
            raw = self.client.getdel(self.key(challenge_id))
        except self._errors() as exc:
            raise MfaUnavailable(f"MFA challenge store unavailable ({type(exc).__name__})") from exc
        return self._decode(challenge_id, raw)


# ================================================================== service


class MfaService:
    """Enrolment, verification, recovery codes, sign-in challenges and turning MFA off.

    ``envelope`` must have the ``mfa`` data key loaded. ``hasher`` hashes
    recovery codes and verifies the current password in :meth:`disable`
    (pass the Auth_Service's ``PasswordHasher``; defaults to :class:`Argon2Hasher`).
    ``clock`` (unix seconds) drives TOTP steps and ``used_at`` timestamps.
    """

    def __init__(
        self,
        store: MfaStore,
        envelope: Envelope,
        *,
        on_security_event: SecurityEventHook,
        hasher: Hasher | None = None,
        challenges: MfaChallengeStore | None = None,
        clock: Clock = time.time,
        issuer: Issuer = default_issuer,
        challenge_ttl: float = CHALLENGE_TTL_SECONDS,
    ) -> None:
        _check_ttl(challenge_ttl)
        self.store = store
        self.envelope = envelope
        self.hasher: Hasher = hasher if hasher is not None else Argon2Hasher()
        self.challenges = challenges
        self.clock = clock
        self.issuer: Issuer = issuer
        self.challenge_ttl = challenge_ttl
        self._on_security_event = on_security_event

    # -- helpers ---------------------------------------------------------

    def _now_dt(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), UTC)

    def _encrypt(self, user_id: uuid.UUID, secret: str) -> bytes:
        return self.envelope.encrypt(MFA_CATEGORY, secret, _secret_aad(user_id))

    def _decrypt(self, user_id: uuid.UUID, secret_ct: bytes) -> str:
        from ddi_ai.security.crypto import DecryptionError

        try:
            return self.envelope.decrypt_text(MFA_CATEGORY, secret_ct, _secret_aad(user_id))
        except DecryptionError:
            pass
        raise MfaUnavailable("MFA secret could not be decrypted")

    async def _state(self, user_id: uuid.UUID) -> MfaState:
        state = await self.store.get_state(user_id)
        if state is None:
            raise LookupError("unknown user")
        return state

    def _new_codes(self) -> tuple[RecoveryCodes, list[str]]:
        codes = generate_recovery_codes()
        hashes = [self.hasher.hash(normalise_recovery_code(c) or "") for c in codes]
        return RecoveryCodes(uuid.uuid4(), tuple(codes)), hashes

    async def is_enabled(self, user_id: uuid.UUID) -> bool:
        state = await self.store.get_state(user_id)
        return state is not None and state.enabled

    # -- enrolment -------------------------------------------------------

    async def begin_enrolment(self, user_id: uuid.UUID, account_name: str) -> Enrolment:
        """New pending secret (replacing any earlier pending one). Raises :class:`MfaAlreadyEnrolled`."""
        if (await self._state(user_id)).enabled:
            raise MfaAlreadyEnrolled()
        issuer = await self.issuer()  # before any secret is stored, so a failure leaves nothing pending
        secret = new_totp_secret()
        if not await self.store.set_pending_secret(user_id, self._encrypt(user_id, secret)):
            raise MfaAlreadyEnrolled()
        return Enrolment(secret=secret, uri=provisioning_uri(secret, account_name, issuer))

    async def confirm_enrolment(self, user_id: uuid.UUID, code: object) -> RecoveryCodes:
        """Enable MFA after a valid TOTP code; returns the 10 recovery codes (shown once)."""
        state = await self._state(user_id)
        if state.enabled:
            raise MfaAlreadyEnrolled()
        if state.secret_ct is None:
            raise MfaNotEnrolled()
        secret = self._decrypt(user_id, state.secret_ct)
        step = match_totp(secret, code, self.clock(), state.last_step)
        if step is None:
            raise MfaCodeInvalid(user_id)
        result, hashes = self._new_codes()
        ok = await self.store.enable(
            user_id, step=step, code_hashes=hashes, batch_id=result.batch_id, now=self._now_dt()
        )
        if not ok:
            raise MfaAlreadyEnrolled()
        return result

    # -- verification ----------------------------------------------------

    async def verify(self, user_id: uuid.UUID, code: object, *, allow_recovery: bool = True) -> Method:
        """Accept a TOTP code (or an unused recovery code) once. Raises :class:`MfaCodeInvalid`."""
        state = await self.store.get_state(user_id)
        if state is None or not state.enabled or state.secret_ct is None:
            raise MfaCodeInvalid(user_id if state is not None else None)
        if normalise_totp(code) is not None:
            secret = self._decrypt(user_id, state.secret_ct)
            step = match_totp(secret, code, self.clock(), state.last_step)
            if step is not None and await self.store.advance_step(user_id, step):
                return "totp"
            raise MfaCodeInvalid(user_id)
        recovery = normalise_recovery_code(code) if allow_recovery else None
        if recovery is not None:
            for stored in await self.store.unused_recovery_codes(user_id):
                if self.hasher.verify(stored.code_hash, recovery):
                    if await self.store.use_recovery_code(user_id, stored.id, self._now_dt()):
                        return "recovery"
                    break
        raise MfaCodeInvalid(user_id)

    async def regenerate_recovery_codes(self, user_id: uuid.UUID) -> RecoveryCodes:
        """New 10 codes; every earlier code stops working. The route should require recent re-auth."""
        if not (await self._state(user_id)).enabled:
            raise MfaNotEnrolled()
        result, hashes = self._new_codes()
        ok = await self.store.replace_recovery_codes(
            user_id, code_hashes=hashes, batch_id=result.batch_id, now=self._now_dt()
        )
        if not ok:
            raise MfaNotEnrolled()
        return result

    async def disable(self, user_id: uuid.UUID, password: object, code: object) -> None:
        """Turn MFA off with the current password and a TOTP code; raises the ``mfa_disabled`` Security_Event."""
        state = await self._state(user_id)
        if not state.enabled:
            raise MfaNotEnrolled()
        if not isinstance(password, str) or not self.hasher.verify(state.password_hash, password):
            raise MfaCredentialsInvalid()
        await self.verify(user_id, code, allow_recovery=False)
        if not await self.store.disable(user_id):
            raise MfaNotEnrolled()
        await self._on_security_event(user_id, SECURITY_EVENT_MFA_DISABLED)

    # -- sign-in challenge -----------------------------------------------

    def _challenge_store(self) -> MfaChallengeStore:
        if self.challenges is None:
            raise MfaUnavailable("no MFA challenge store configured")
        return self.challenges

    def start_challenge(self, user_id: uuid.UUID, meta: Mapping[str, str] | None = None) -> Challenge:
        """5-minute challenge after a correct password; no Session is issued yet."""
        return self._challenge_store().create(user_id, self.challenge_ttl, meta)

    async def complete_challenge(self, challenge_id: object, code: object) -> tuple[Challenge, Method]:
        """Verify ``code`` for the challenge's user and delete the challenge.

        Raises :class:`MfaCodeInvalid` for an unknown/expired challenge
        (``user_id`` None) or an invalid/used code (challenge kept until expiry).
        """
        store = self._challenge_store()
        challenge = store.get(challenge_id)
        if challenge is None:
            raise MfaCodeInvalid()
        method = await self.verify(challenge.user_id, code)
        if store.consume(challenge_id) is None:  # expired or completed concurrently
            raise MfaCodeInvalid(challenge.user_id)
        return challenge, method
