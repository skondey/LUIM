"""Signed media URLs (design: Access_Gate "Media"; Req 7.6, 7.7, 7.12).

Stored course files are never served directly. ``GET /api/media/sign`` authorises
the caller and returns::

    /api/media/f/<path>?u=<uid>&exp=<unix>&sig=<hex>

``sig = HMAC-SHA256(LUIM_SIGNING_KEY, "<path>|<uid>|<exp>")`` (lower-case hex).
A URL is scoped to one file and one user and expires after
``access.signed_url_ttl_minutes`` (1..60, default 10). Expired or revoked
Entitlements get no new URLs (the sign route runs ``decide()``), and URLs issued
before the change die within that TTL (Req 7.12).

:meth:`MediaSigner.verify` checks, in this order: input formats, the signature
(constant time, ``hmac.compare_digest``), then the expiry. Every failure raises
the same :class:`SignedUrlError` so a caller cannot tell an expired link from a
tampered one or one issued for another file (Req 7.7). ``reason`` is for logs only.

Paths are storage keys such as ``courses/docker/videos/s01e01.mp4``. They must
already be canonical: charset ``[A-Za-z0-9._/-]``, at most 512 characters, no
leading ``/``, no empty segment and no segment starting with ``.`` (which rules
out ``.`` and ``..``). Nothing is normalised, so the signed path, the verified
path and the served storage key are the same string. Because ``|`` and newlines
are outside the path and uid charsets, the message cannot collide with the
publisher's ``"<key>\\n<expires>"`` format that shares ``LUIM_SIGNING_KEY``.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeGuard
from urllib.parse import quote, urlencode

logger = logging.getLogger(__name__)

MEDIA_FILE_ROUTE = "/api/media/f"
MIN_SIGNING_KEY_BYTES = 16  # same floor as the publisher signer; prod secrets check enforces 32
MAX_PATH_CHARS = 512
MAX_UID_CHARS = 128
MAX_TTL_SECONDS = 60 * 60  # Req 7.6: at most 60 minutes
# Tolerated clock difference between the signing and the serving process.
CLOCK_SKEW_SECONDS = 30

LINK_INVALID = "media_link_invalid"

_PATH = re.compile(rf"[A-Za-z0-9._/-]{{1,{MAX_PATH_CHARS}}}")
_UID = re.compile(rf"[A-Za-z0-9._:@-]{{1,{MAX_UID_CHARS}}}")
_EXP = re.compile(r"[0-9]{1,12}")
_SIG = re.compile(r"[0-9a-f]{64}")


class MediaPathError(ValueError):
    """The path is not a canonical, root-relative storage key."""


class SignedUrlError(ValueError):
    """A signed URL is malformed, tampered with, issued for another file or expired.

    ``str(exc)`` is always :data:`LINK_INVALID`; ``reason`` says why (logs only).
    """

    def __init__(self, reason: str) -> None:
        super().__init__(LINK_INVALID)
        self.reason = reason


class SigningKeyMissingError(RuntimeError):
    """No usable ``LUIM_SIGNING_KEY`` where one is required (prod)."""


def validate_media_path(path: object) -> str:
    """Return ``path`` unchanged if it is a canonical storage key, else raise :class:`MediaPathError`."""
    if not isinstance(path, str) or not _PATH.fullmatch(path) or path.startswith("/"):
        raise MediaPathError("invalid media path")
    if any(segment == "" or segment.startswith(".") for segment in path.split("/")):
        raise MediaPathError("invalid media path")
    return path


def _valid_uid(uid: object) -> TypeGuard[str]:
    return isinstance(uid, str) and bool(_UID.fullmatch(uid))


@dataclass(frozen=True)
class SignedMedia:
    """One issued signed URL."""

    path: str
    uid: str
    exp: int
    sig: str

    @property
    def url(self) -> str:
        query = urlencode({"u": self.uid, "exp": str(self.exp), "sig": self.sig})
        return f"{MEDIA_FILE_ROUTE}/{quote(self.path, safe='/')}?{query}"

    @property
    def expires_at(self) -> datetime:
        return datetime.fromtimestamp(self.exp, tz=UTC)


class MediaSigner:
    """HMAC-SHA256 signer/verifier for per-user, per-file media URLs."""

    def __init__(self, key: bytes, *, ttl_seconds: int, clock: Callable[[], float] = time.time) -> None:
        if not isinstance(key, bytes) or len(key) < MIN_SIGNING_KEY_BYTES:
            raise ValueError(f"signing key must be at least {MIN_SIGNING_KEY_BYTES} bytes")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 1 <= ttl_seconds <= MAX_TTL_SECONDS:
            raise ValueError(f"ttl_seconds must be an integer in 1..{MAX_TTL_SECONDS}")
        self._key = key
        self._ttl = ttl_seconds
        self._clock = clock

    @property
    def ttl_seconds(self) -> int:
        return self._ttl

    def _mac(self, path: str, uid: str, exp: int) -> str:
        message = f"{path}|{uid}|{exp}".encode("ascii")
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()

    def sign(self, path: str, uid: str, *, now: float | None = None) -> SignedMedia:
        """Sign ``path`` for user ``uid``, valid for the configured TTL from ``now``."""
        path = validate_media_path(path)
        if not _valid_uid(uid):
            raise ValueError("invalid user id for a signed URL")
        issued = self._clock() if now is None else now
        exp = int(issued) + self._ttl
        return SignedMedia(path=path, uid=uid, exp=exp, sig=self._mac(path, uid, exp))

    def verify(self, path: object, uid: object, exp: object, sig: object, *, now: float | None = None) -> SignedMedia:
        """Return the verified :class:`SignedMedia`; raise :class:`SignedUrlError` on any failure.

        ``exp`` may be an ``int`` or the decimal string from the query string.
        """
        try:
            key = validate_media_path(path)
        except MediaPathError:
            raise SignedUrlError("bad_path") from None
        if not _valid_uid(uid):
            raise SignedUrlError("bad_uid")
        if isinstance(exp, int) and not isinstance(exp, bool):
            exp_value = exp
        elif isinstance(exp, str) and _EXP.fullmatch(exp):
            exp_value = int(exp)
        else:
            raise SignedUrlError("bad_exp")
        if not isinstance(sig, str) or not _SIG.fullmatch(sig):
            raise SignedUrlError("bad_sig_format")
        expected = self._mac(key, uid, exp_value)
        if not hmac.compare_digest(expected.encode("ascii"), sig.encode("ascii")):
            raise SignedUrlError("bad_signature")
        current = self._clock() if now is None else now
        if current >= exp_value:
            raise SignedUrlError("expired")
        if exp_value - current > self._ttl + CLOCK_SKEW_SECONDS:
            # Longer-lived than the current TTL allows (e.g. TTL lowered since issue): fail closed.
            raise SignedUrlError("lifetime_exceeds_ttl")
        return SignedMedia(path=key, uid=uid, exp=exp_value, sig=sig)


_ephemeral_key: bytes | None = None


def _process_key() -> bytes:
    """Random per-process key for dev/test without ``LUIM_SIGNING_KEY`` (links die with the process)."""
    global _ephemeral_key
    if _ephemeral_key is None:
        logger.warning("DDI_SIGNING_KEY not set: media URLs use a random per-process key")
        _ephemeral_key = os.urandom(32)
    return _ephemeral_key


def signer_from_config(config: Any, *, clock: Callable[[], float] = time.time) -> MediaSigner:
    """Signer from ``LUIM_SIGNING_KEY`` and ``access.signed_url_ttl_minutes``. Prod refuses without a key."""
    secret = config.secrets.ddi_signing_key
    raw = secret.get_secret_value().encode("utf-8") if secret is not None else b""
    if not raw:
        if config.profile == "prod":
            raise SigningKeyMissingError("DDI_SIGNING_KEY is not set; refusing to sign media URLs in prod")
        raw = _process_key()
    elif len(raw) < MIN_SIGNING_KEY_BYTES:
        raise SigningKeyMissingError(f"DDI_SIGNING_KEY must be at least {MIN_SIGNING_KEY_BYTES} characters")
    ttl_seconds = int(config.access.signed_url_ttl_minutes) * 60
    return MediaSigner(raw, ttl_seconds=ttl_seconds, clock=clock)


__all__ = [
    "CLOCK_SKEW_SECONDS",
    "LINK_INVALID",
    "MAX_PATH_CHARS",
    "MAX_UID_CHARS",
    "MEDIA_FILE_ROUTE",
    "MediaPathError",
    "MediaSigner",
    "SignedMedia",
    "SignedUrlError",
    "SigningKeyMissingError",
    "signer_from_config",
    "validate_media_path",
]
