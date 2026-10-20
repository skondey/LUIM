"""JWT keyring and access tokens (Req 16.6, 18.10, 18.12, 23.7; design: Sessions / JWT keyring).

Keys
----
* Signing keys live in ``jwt_keys(kid, key_ct, created_at, retired_at)``. ``key_ct``
  is the HS256 key encrypted with the Envelope category :data:`JWT_KEY_CATEGORY`
  (a data key wrapped by the KEK ``DDI_DATA_KEK``), bound to the row with
  AAD ``jwt_keys.key_ct.<kid>``. Key values are never logged, returned or shown
  in ``repr``; only ``kid`` values are.
* ``JWT_SECRET`` from the environment seeds kid :data:`ENV_KID` (``env-1``) when the
  table has no keys at all. Afterwards the table is authoritative.
* The signing key is the newest key with ``retired_at IS NULL``. :meth:`JwtKeyring.rotate`
  inserts a fresh 512-bit key and retires every other active key in one
  transaction. A retired key stays verify-only while ``now < retired_at + 7 days``
  (:data:`VERIFY_GRACE`, the refresh-token lifetime of Req 18.10); after that its
  tokens are rejected (Req 16.6). Rotation signs nobody out (Req 23.7).
* Every token carries the ``kid`` header. A token without one, with an unknown,
  expired-grace or over-long ``kid``, or with any algorithm other than HS256 is
  rejected.

Multi-worker behaviour: each worker holds the decrypted keys in memory. An
unknown ``kid`` triggers a reload from the store (at most once per
:data:`UNKNOWN_KID_REFRESH_GAP`), so a token signed by a worker that has
already rotated verifies everywhere. :meth:`JwtKeyring.ensure_fresh` (call it
before issuing) reloads every ``refresh_interval`` so all workers switch to the
new signing key shortly after a rotation.

Access tokens
-------------
Claims: ``sub`` (user id), ``sid`` (Session id), ``ep`` (security epoch),
``type="access"``, ``iss``, ``iat``, ``exp``, ``jti``. Lifetime is at most 15
minutes (:data:`MAX_ACCESS_TTL`; longer configured values are clamped with a
warning). There are no stateless refresh JWTs: refresh tokens are opaque and
server-side (``ddi_ai.accounts.sessions``, task 7.7).

:class:`JwtKeyring` implements :class:`ddi_ai.access.gate.TokenVerifier`:
:meth:`~JwtKeyring.verify_access` returns :class:`~ddi_ai.access.gate.AccessClaims`
or raises :class:`~ddi_ai.access.gate.TokenInvalid`. Revocation (``sid`` /
``ep``) is checked by the Gate, not here. Expiry is checked against the
injectable clock with no leeway: a token is valid while ``now < exp``.

``jwt`` (PyJWT), ``cryptography`` and SQLAlchemy are imported lazily.
"""

from __future__ import annotations

import hmac
import logging
import secrets
import threading
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from ddi_ai.access.gate import AccessClaims, TokenInvalid

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.security.crypto import Envelope

__all__ = [
    "ACCESS_TOKEN_TYPE",
    "ENV_KID",
    "JWT_ALGORITHM",
    "JWT_ISSUER",
    "JWT_KEY_CATEGORY",
    "MAX_ACCESS_TTL",
    "VERIFY_GRACE",
    "InMemoryJwtKeyStore",
    "JwtKey",
    "JwtKeyStore",
    "JwtKeyring",
    "JwtKeyringError",
    "JwtUnavailableError",
    "SqlJwtKeyStore",
    "StoredJwtKey",
    "UnknownKeyId",
    "key_aad",
    "new_kid",
]

logger = logging.getLogger(__name__)

JWT_ALGORITHM = "HS256"
JWT_ISSUER = "ddi-ai"
ACCESS_TOKEN_TYPE = "access"
ENV_KID = "env-1"
JWT_KEY_CATEGORY = "jwt"
MIN_KEY_BYTES = 32  # same floor as JWT_SECRET (Req 16.5)
GENERATED_KEY_BYTES = 64  # 512-bit HS256 keys from rotation
MAX_ACCESS_TTL = timedelta(minutes=15)
VERIFY_GRACE = timedelta(days=7)
MAX_KID_LENGTH = 64  # jwt_keys.kid is VARCHAR(64)
MAX_TOKEN_LENGTH = 4096
MAX_CLAIM_ID_LENGTH = 128
DEFAULT_REFRESH_INTERVAL = timedelta(seconds=30)
UNKNOWN_KID_REFRESH_GAP = timedelta(seconds=1)
_REQUIRED_CLAIMS = ["exp", "iat", "sub", "type", "iss"]


class JwtKeyringError(RuntimeError):
    """The keyring cannot sign (no active key, no store for rotation, bad key material)."""


class JwtUnavailableError(RuntimeError):
    """PyJWT is not installed."""


class UnknownKeyId(TokenInvalid):
    """The ``kid`` header names no key this keyring knows (may trigger a reload)."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _jwt() -> Any:
    try:
        import jwt
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise JwtUnavailableError("PyJWT is not installed (see requirements.txt)") from exc
    return jwt


def key_aad(kid: str) -> bytes:
    """Associated data binding a ciphertext to its ``jwt_keys`` row."""
    from ddi_ai.security.crypto import aad

    return aad("jwt_keys", "key_ct", kid)


def new_kid(now: datetime) -> str:
    """A fresh, sortable key id such as ``k20250101T120000-1a2b3c4d``."""
    return f"k{now.astimezone(UTC):%Y%m%dT%H%M%S}-{secrets.token_hex(4)}"


def _secret_bytes(secret: str | bytes) -> bytes:
    raw = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
    if len(raw) < MIN_KEY_BYTES:
        raise JwtKeyringError(f"JWT signing keys must be at least {MIN_KEY_BYTES} bytes")
    return raw


# ================================================================== keys


@dataclass(frozen=True)
class StoredJwtKey:
    """One ``jwt_keys`` row. ``key_ct`` is ciphertext; it is still kept out of ``repr``."""

    kid: str
    key_ct: bytes = field(repr=False)
    created_at: datetime
    retired_at: datetime | None = None


@dataclass(frozen=True)
class JwtKey:
    """A decrypted key. ``secret`` never appears in ``repr`` or logs."""

    kid: str
    secret: bytes = field(repr=False)
    created_at: datetime
    retired_at: datetime | None = None

    @property
    def active(self) -> bool:
        return self.retired_at is None

    def verifies_at(self, now: datetime, grace: timedelta = VERIFY_GRACE) -> bool:
        """Active keys always verify; retired ones while ``now < retired_at + grace``."""
        return self.retired_at is None or now < self.retired_at + grace


def _signing_key(keys: Iterable[JwtKey]) -> JwtKey | None:
    active = [k for k in keys if k.active]
    return max(active, key=lambda k: (k.created_at, k.kid)) if active else None


# ================================================================== stores


@runtime_checkable
class JwtKeyStore(Protocol):
    """Persistence of encrypted keys. Every method is atomic."""

    async def list_keys(self) -> list[StoredJwtKey]: ...

    async def seed(self, key: StoredJwtKey) -> bool:
        """Insert ``key`` only if there are no keys at all; True if it was inserted."""
        ...

    async def rotate(self, key: StoredJwtKey, now: datetime) -> None:
        """Set ``retired_at = now`` on every active key and insert ``key`` (one transaction)."""
        ...


class InMemoryJwtKeyStore:
    """Dict-backed store (tests, DB-less development). Holds ciphertexts only."""

    def __init__(self) -> None:
        self.rows: dict[str, StoredJwtKey] = {}
        self._lock = threading.Lock()

    async def list_keys(self) -> list[StoredJwtKey]:
        with self._lock:
            return list(self.rows.values())

    async def seed(self, key: StoredJwtKey) -> bool:
        with self._lock:
            if self.rows:
                return False
            self.rows[key.kid] = key
            return True

    async def rotate(self, key: StoredJwtKey, now: datetime) -> None:
        with self._lock:
            if key.kid in self.rows:
                raise ValueError("duplicate kid")
            for kid, row in list(self.rows.items()):
                if row.retired_at is None:
                    self.rows[kid] = StoredJwtKey(row.kid, row.key_ct, row.created_at, now)
            self.rows[key.kid] = key


class SqlJwtKeyStore:
    """Postgres ``jwt_keys`` (migration 0005); one transaction per call."""

    def __init__(self, sessionmaker: Callable[[], Any] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    @staticmethod
    def _table() -> Any:
        from ddi_ai.db.tables import JwtKey as JwtKeyRow

        return JwtKeyRow.__table__

    async def list_keys(self) -> list[StoredJwtKey]:
        from sqlalchemy import select

        t = self._table()
        async with self._maker()() as session:
            rows = (await session.execute(select(t.c.kid, t.c.key_ct, t.c.created_at, t.c.retired_at))).all()
        return [StoredJwtKey(str(r.kid), bytes(r.key_ct), r.created_at, r.retired_at) for r in rows]

    async def seed(self, key: StoredJwtKey) -> bool:
        from sqlalchemy import func, insert, select
        from sqlalchemy.exc import IntegrityError

        t = self._table()
        async with self._maker()() as session:
            if int((await session.execute(select(func.count()).select_from(t))).scalar_one()):
                return False
            try:
                await session.execute(
                    insert(t).values(kid=key.kid, key_ct=key.key_ct, created_at=key.created_at, retired_at=None)
                )
                await session.commit()
            except IntegrityError:  # another worker seeded concurrently
                await session.rollback()
                return False
        return True

    async def rotate(self, key: StoredJwtKey, now: datetime) -> None:
        from sqlalchemy import insert, select, update

        t = self._table()
        async with self._maker()() as session:
            # Serialise concurrent rotations: the later one also retires the earlier new key.
            await session.execute(select(t.c.kid).where(t.c.retired_at.is_(None)).with_for_update())
            await session.execute(update(t).where(t.c.retired_at.is_(None)).values(retired_at=now))
            await session.execute(
                insert(t).values(kid=key.kid, key_ct=key.key_ct, created_at=key.created_at, retired_at=None)
            )
            await session.commit()


# ================================================================== keyring


class JwtKeyring:
    """Signs access tokens with the current key and verifies them by ``kid``.

    Build with :meth:`load` (store-backed, encrypted keys) or :meth:`from_secret`
    (in-memory ``env-1`` only, for tests and DB-less development).
    """

    def __init__(
        self,
        keys: Iterable[JwtKey] = (),
        *,
        store: JwtKeyStore | None = None,
        envelope: Envelope | None = None,
        access_ttl: timedelta = MAX_ACCESS_TTL,
        grace: timedelta = VERIFY_GRACE,
        clock: Callable[[], datetime] = _utc_now,
        issuer: str = JWT_ISSUER,
        refresh_interval: timedelta = DEFAULT_REFRESH_INTERVAL,
    ) -> None:
        if access_ttl <= timedelta(0):
            raise ValueError("access token TTL must be positive")
        if access_ttl > MAX_ACCESS_TTL:
            logger.warning(
                "access token TTL %s exceeds the %s maximum; using %s", access_ttl, MAX_ACCESS_TTL, MAX_ACCESS_TTL
            )
            access_ttl = MAX_ACCESS_TTL
        if grace < timedelta(0):
            raise ValueError("verification grace must not be negative")
        self.store = store
        self.envelope = envelope
        self.access_ttl = access_ttl
        self.grace = grace
        self.clock = clock
        self.issuer = issuer
        self.refresh_interval = refresh_interval
        self._lock = threading.Lock()
        self._keys: dict[str, JwtKey] = {k.kid: k for k in keys}
        self._last_refresh: datetime | None = None
        self._last_unknown_refresh: datetime | None = None

    def __repr__(self) -> str:  # kids only, never key material
        return f"JwtKeyring(current={self.current_kid!r}, kids={sorted(self._keys)}, access_ttl={self.access_ttl})"

    # ---------------------------------------------------------------- construction

    @classmethod
    def from_secret(cls, secret: str | bytes, **kwargs: Any) -> JwtKeyring:
        """In-memory keyring whose only key is ``env-1`` = ``secret`` (no persistence)."""
        clock = kwargs.get("clock", _utc_now)
        return cls([JwtKey(ENV_KID, _secret_bytes(secret), clock())], **kwargs)

    @classmethod
    async def load(
        cls,
        store: JwtKeyStore,
        envelope: Envelope,
        *,
        seed_secret: str | bytes | None = None,
        **kwargs: Any,
    ) -> JwtKeyring:
        """Keyring over ``store``; seeds ``env-1`` from ``seed_secret`` (``JWT_SECRET``) into an empty store.

        Raises :class:`~ddi_ai.security.crypto.KeyUnavailableError` without the
        ``jwt`` data key, :class:`~ddi_ai.security.crypto.DecryptionError` if a
        usable key does not decrypt (wrong KEK: fail closed at startup) and
        :class:`JwtKeyringError` if there is no active signing key.
        """
        keyring = cls(store=store, envelope=envelope, **kwargs)
        keyring._require_envelope()
        seed = _secret_bytes(seed_secret) if seed_secret else None
        if seed is not None:
            now = keyring._now()
            ct = envelope.encrypt(JWT_KEY_CATEGORY, seed, key_aad(ENV_KID))
            if await store.seed(StoredJwtKey(ENV_KID, ct, now)):
                logger.info("seeded JWT signing key %s from JWT_SECRET", ENV_KID)
        await keyring.refresh()
        if keyring.current_kid is None:
            raise JwtKeyringError("no active JWT signing key (set JWT_SECRET or rotate the key)")
        env_key = keyring._keys.get(ENV_KID)
        if seed is not None and env_key is not None and not hmac.compare_digest(env_key.secret, seed):
            logger.warning("JWT_SECRET differs from the stored %s key; the stored keyring is used", ENV_KID)
        return keyring

    def _require_envelope(self) -> Envelope:
        if self.envelope is None:
            raise JwtKeyringError("a store-backed keyring needs an Envelope")
        if not self.envelope.has_data_key(JWT_KEY_CATEGORY):
            from ddi_ai.security.crypto import KeyUnavailableError

            raise KeyUnavailableError(f"no data key loaded for category {JWT_KEY_CATEGORY!r}")
        return self.envelope

    # ---------------------------------------------------------------- state

    def _now(self) -> datetime:
        now = self.clock()
        if now.tzinfo is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return now.astimezone(UTC)

    @property
    def current_kid(self) -> str | None:
        key = _signing_key(self._keys.values())
        return key.kid if key is not None else None

    def verifying_kids(self) -> list[str]:
        """Kids whose tokens currently verify (active plus retired within the grace period)."""
        now = self._now()
        return sorted(k.kid for k in self._keys.values() if k.verifies_at(now, self.grace))

    async def refresh(self) -> None:
        """Reload keys from the store; keys past their grace period are not decrypted."""
        if self.store is None:
            return
        envelope = self._require_envelope()
        now = self._now()
        keys: dict[str, JwtKey] = {}
        for row in await self.store.list_keys():
            if row.retired_at is not None and now >= row.retired_at + self.grace:
                continue
            secret = envelope.decrypt(JWT_KEY_CATEGORY, row.key_ct, key_aad(row.kid))
            keys[row.kid] = JwtKey(row.kid, _secret_bytes(secret), row.created_at, row.retired_at)
        with self._lock:
            self._keys = keys
            self._last_refresh = now

    async def ensure_fresh(self) -> None:
        """Reload when the last load is older than ``refresh_interval`` (call before issuing).

        A failed reload keeps the cached keys (logged), so issuing keeps working
        during a short database outage.
        """
        if self.store is None:
            return
        now = self._now()
        last = self._last_refresh
        if last is not None and last <= now < last + self.refresh_interval:
            return
        try:
            await self.refresh()
        except Exception as exc:  # noqa: BLE001 - keep serving with the cached keys
            logger.warning("JWT keyring reload failed (%s); using cached keys", type(exc).__name__)

    async def rotate(self) -> str:
        """Make a fresh key the signing key; the previous one stays verify-only for ``grace``.

        Returns the new ``kid`` (never the key). The caller audits the action (Req 23.7).
        """
        now = self._now()
        kid = new_kid(now)
        secret = secrets.token_bytes(GENERATED_KEY_BYTES)
        if self.store is None:
            with self._lock:
                keys = {
                    k.kid: (JwtKey(k.kid, k.secret, k.created_at, now) if k.active else k)
                    for k in self._keys.values()
                }
                keys[kid] = JwtKey(kid, secret, now)
                self._keys = keys
        else:
            envelope = self._require_envelope()
            ct = envelope.encrypt(JWT_KEY_CATEGORY, secret, key_aad(kid))
            await self.store.rotate(StoredJwtKey(kid, ct, now), now)
            await self.refresh()
        logger.info("rotated JWT signing key; new kid %s", kid)
        return kid

    # ---------------------------------------------------------------- signing

    def sign(self, payload: Mapping[str, Any]) -> str:
        """Sign ``payload`` with the current key, adding the ``kid`` header."""
        key = _signing_key(self._keys.values())
        if key is None:
            raise JwtKeyringError("no active JWT signing key")
        return str(_jwt().encode(dict(payload), key.secret, algorithm=JWT_ALGORITHM, headers={"kid": key.kid}))

    def issue_access(self, user_id: str, session_id: str, epoch: int) -> str:
        """Access token (lifetime ``access_ttl`` <= 15 min) with ``sub``, ``sid`` and ``ep``."""
        if not user_id or not session_id:
            raise ValueError("user_id and session_id are required")
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0:
            raise ValueError("epoch must be a non-negative int")
        now = self._now()
        return self.sign({
            "sub": str(user_id),
            "sid": str(session_id),
            "ep": epoch,
            "type": ACCESS_TOKEN_TYPE,
            "iss": self.issuer,
            "iat": int(now.timestamp()),
            "exp": int((now + self.access_ttl).timestamp()),
            "jti": uuid.uuid4().hex,
        })

    # ---------------------------------------------------------------- verification

    def decode(self, token: object, expected_type: str) -> dict[str, Any]:
        """Verify signature (by ``kid``), issuer, expiry and ``type``; return the claims.

        Raises :class:`UnknownKeyId` for an unknown ``kid`` and :class:`TokenInvalid`
        (message ``"token has expired"`` or ``"invalid token"``) otherwise.
        """
        jwt = _jwt()
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
            raise TokenInvalid("invalid token")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError:
            raise TokenInvalid("invalid token") from None
        kid = header.get("kid")
        if header.get("alg") != JWT_ALGORITHM or not isinstance(kid, str) or not kid or len(kid) > MAX_KID_LENGTH:
            raise TokenInvalid("invalid token")
        now = self._now()
        key = self._keys.get(kid)
        if key is None:
            raise UnknownKeyId("invalid token")
        if not key.verifies_at(now, self.grace):
            raise TokenInvalid("invalid token")  # retired and past the grace period
        try:
            data = jwt.decode(
                token,
                key.secret,
                algorithms=[JWT_ALGORITHM],  # pinned: no "none", no algorithm confusion
                issuer=self.issuer,
                options={
                    "require": _REQUIRED_CLAIMS,
                    # exp is checked below against the injectable clock.
                    "verify_exp": False,
                    "verify_iat": False,
                    "verify_nbf": False,
                },
            )
        except jwt.InvalidTokenError:
            raise TokenInvalid("invalid token") from None
        exp = data.get("exp")
        if isinstance(exp, bool) or not isinstance(exp, int):
            raise TokenInvalid("invalid token")
        if now.timestamp() >= exp:
            raise TokenInvalid("token has expired")
        if data.get("type") != expected_type:
            raise TokenInvalid(f"expected an {expected_type} token")
        subject = data.get("sub")
        if not isinstance(subject, str) or not subject or len(subject) > MAX_CLAIM_ID_LENGTH:
            raise TokenInvalid("invalid token")
        data["_kid"] = kid
        return data

    def verify_access_sync(self, token: object) -> AccessClaims:
        """:class:`AccessClaims` of a valid access token; raises :class:`TokenInvalid`."""
        data = self.decode(token, ACCESS_TOKEN_TYPE)
        sid, epoch = data.get("sid"), data.get("ep")
        if not isinstance(sid, str) or not sid or len(sid) > MAX_CLAIM_ID_LENGTH:
            raise TokenInvalid("invalid token")
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0:
            raise TokenInvalid("invalid token")
        return AccessClaims(
            user_id=data["sub"],
            session_id=sid,
            epoch=epoch,
            kid=data["_kid"],
            expires_at=datetime.fromtimestamp(data["exp"], UTC),
        )

    async def verify_access(self, token: str) -> AccessClaims:
        """:class:`~ddi_ai.access.gate.TokenVerifier` entry point.

        An unknown ``kid`` reloads the keys once (rate limited) and retries, so a
        rotation on another worker never fails a request. A store failure during
        that reload propagates (the Gate answers 503, fail closed).
        """
        try:
            return self.verify_access_sync(token)
        except UnknownKeyId:
            if not self._may_reload_for_unknown_kid():
                raise
        await self.refresh()
        return self.verify_access_sync(token)

    def _may_reload_for_unknown_kid(self) -> bool:
        if self.store is None:
            return False
        now = self._now()
        with self._lock:
            last = self._last_unknown_refresh
            if last is not None and last <= now < last + UNKNOWN_KID_REFRESH_GAP:
                return False
            self._last_unknown_refresh = now
        return True
