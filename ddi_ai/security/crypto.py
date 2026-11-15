"""Field-level envelope encryption and the email blind index (Req 13.3, 16.3, 16.9).

Envelope encryption
-------------------
:class:`Envelope` holds one random 256-bit data key (DEK) per category
(``email``, ``voice``, ``mfa`` ...). Each DEK is stored only in wrapped form
(``encryption_keys.wrapped_dek``), encrypted under the key-encryption key (KEK)
that comes from ``LUIM_DATA_KEK`` in the environment (``DDI_DATA_KEK`` is still read) and never from Postgres,
storage or backups (Req 16.3).

Both layers use AES-256-GCM with a fresh 96-bit random nonce per message:

* field ciphertext: AAD = ``table.column.row_id`` (see :func:`aad`), so a
  ciphertext copied to another row or column does not decrypt;
* wrapped DEK: AAD = ``ddi-ai:dek:<category>``, so a DEK cannot be swapped
  between categories.

Blob layout: ``version (1 byte) || nonce (12 bytes) || ciphertext || tag (16 bytes)``.

Any failure in :meth:`Envelope.decrypt` (wrong key, wrong AAD, modified byte,
truncated blob, missing DEK) raises :class:`DecryptionError` and returns no
data (Req 16.9). The exception message is fixed and never contains plaintext,
key material or the ciphertext.

The KEK secret is a string of at least 32 characters (``openssl rand -hex 32``);
the 32-byte AES key is derived from it with HKDF-SHA256 so any sufficiently
long secret format works.

Blind index
-----------
:func:`blind_index` = HMAC-SHA256(``LUIM_INDEX_KEY``, trimmed + casefolded email)
as 64 lowercase hex characters (``users.email_hmac CHAR(64)``). Equal lookup on
it gives exact, case-insensitive matching and nothing else: no partial or
prefix search is possible (Req 13.3).

This module is pure: no database imports. Its only ddi_ai import is
:mod:`ddi_ai.config.env_names`, which reads the two key variables. Callers load
and persist wrapped DEKs themselves.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from collections.abc import Mapping

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ddi_ai.config.env_names import read

__all__ = [
    "DATA_KEK_ENV",
    "INDEX_KEY_ENV",
    "MIN_SECRET_LENGTH",
    "DecryptionError",
    "Envelope",
    "KeyUnavailableError",
    "aad",
    "blind_index",
    "normalise_email",
]

DATA_KEK_ENV = "LUIM_DATA_KEK"
INDEX_KEY_ENV = "LUIM_INDEX_KEY"
# Names used in error messages: the LUIM name, then the deprecated DDI_ name that is still read.
_DATA_KEK_LABEL = f"{DATA_KEK_ENV} (or its deprecated name DDI_DATA_KEK)"
_INDEX_KEY_LABEL = f"{INDEX_KEY_ENV} (or its deprecated name DDI_INDEX_KEY)"
MIN_SECRET_LENGTH = 32  # same floor as secrets_check (Req 16.5)

_FORMAT_VERSION = 1
_NONCE_BYTES = 12  # 96-bit GCM nonce
_TAG_BYTES = 16
_KEY_BYTES = 32  # AES-256
_HEADER_BYTES = 1 + _NONCE_BYTES
_KEK_HKDF_INFO = b"ddi-ai:kek:v1"


class DecryptionError(Exception):
    """Decryption failed. Carries no plaintext, key or ciphertext details."""

    def __init__(self, message: str = "decryption failed") -> None:
        super().__init__(message)


class KeyUnavailableError(RuntimeError):
    """A required key (KEK, index key or category DEK) is missing or too short."""


def _secret_bytes(secret: object, setting: str) -> bytes:
    """Return the raw bytes of ``secret`` (str, bytes or a ``SecretStr``-like object)."""
    if secret is not None and hasattr(secret, "get_secret_value"):
        secret = secret.get_secret_value()
    if isinstance(secret, str):
        raw = secret.encode("utf-8")
    elif isinstance(secret, (bytes, bytearray)):
        raw = bytes(secret)
    elif secret is None:
        raw = b""
    else:
        raise TypeError(f"{setting} must be str or bytes")
    if len(raw) < MIN_SECRET_LENGTH:
        # Name the setting, never the value.
        raise KeyUnavailableError(f"{setting} is missing or shorter than {MIN_SECRET_LENGTH} characters")
    return raw


def _derive_key(secret: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=_KEY_BYTES, salt=None, info=info).derive(secret)


def _to_bytes(value: bytes | str, name: str) -> bytes:
    if isinstance(value, str):
        return value.encode("utf-8")
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    raise TypeError(f"{name} must be bytes or str")


def aad(table: str, column: str, row_id: object) -> bytes:
    """Associated data for a field: ``table.column.row_id`` as UTF-8."""
    return f"{table}.{column}.{row_id}".encode("utf-8")


def _seal(key: bytes, plaintext: bytes, associated: bytes) -> bytes:
    nonce = os.urandom(_NONCE_BYTES)
    return bytes([_FORMAT_VERSION]) + nonce + AESGCM(key).encrypt(nonce, plaintext, associated)


def _open(key: bytes, blob: bytes, associated: bytes) -> bytes:
    """Decrypt ``blob``; raise :class:`DecryptionError` on any failure."""
    try:
        if len(blob) < _HEADER_BYTES + _TAG_BYTES or blob[0] != _FORMAT_VERSION:
            raise ValueError
        nonce = blob[1:_HEADER_BYTES]
        return AESGCM(key).decrypt(nonce, blob[_HEADER_BYTES:], associated)
    except (InvalidTag, ValueError, TypeError):
        pass
    # Raised outside the except block so no cause/context is chained.
    raise DecryptionError()


def _dek_aad(category: str) -> bytes:
    return f"ddi-ai:dek:{category}".encode("utf-8")


class Envelope:
    """Per-category data keys wrapped by the KEK; AES-256-GCM field encryption.

    ``wrapped_keys`` maps category to the stored ``wrapped_dek`` bytes
    (``encryption_keys`` rows). A wrapped key that does not unwrap under this
    KEK raises :class:`DecryptionError` at construction, so a wrong KEK fails
    closed at startup instead of at first use.
    """

    def __init__(
        self,
        kek: bytes | str | object,
        wrapped_keys: Mapping[str, bytes] | None = None,
        *,
        kek_version: int = 1,
    ) -> None:
        self._kek = _derive_key(_secret_bytes(kek, _DATA_KEK_LABEL), _KEK_HKDF_INFO)
        self.kek_version = kek_version
        self._deks: dict[str, bytes] = {}
        self._wrapped: dict[str, bytes] = {}
        for category, wrapped in (wrapped_keys or {}).items():
            self.load_data_key(category, wrapped)

    def __repr__(self) -> str:  # never show key material
        return f"Envelope(kek_version={self.kek_version}, categories={sorted(self._deks)})"

    @classmethod
    def from_env(
        cls, wrapped_keys: Mapping[str, bytes] | None = None, *, kek_version: int = 1
    ) -> Envelope:
        """Build from ``LUIM_DATA_KEK`` (or ``DDI_DATA_KEK``).

        Raises :class:`KeyUnavailableError` if it is unset or too short.
        """
        return cls(read(os.environ, "DATA_KEK"), wrapped_keys, kek_version=kek_version)

    # -- data keys -------------------------------------------------------

    def create_data_key(self, category: str) -> bytes:
        """Generate a DEK for ``category`` and return it wrapped, for persisting.

        Raises ``ValueError`` if the category already has a key, so an existing
        key is never silently replaced (that would orphan its ciphertexts).
        """
        if category in self._deks:
            raise ValueError(f"data key for category {category!r} already exists")
        dek = AESGCM.generate_key(bit_length=256)
        wrapped = _seal(self._kek, dek, _dek_aad(category))
        self._deks[category] = dek
        self._wrapped[category] = wrapped
        return wrapped

    def load_data_key(self, category: str, wrapped: bytes) -> None:
        """Unwrap a stored DEK; raise :class:`DecryptionError` if it does not unwrap."""
        wrapped = _to_bytes(wrapped, "wrapped")
        dek = _open(self._kek, wrapped, _dek_aad(category))
        if len(dek) != _KEY_BYTES:
            raise DecryptionError()
        self._deks[category] = dek
        self._wrapped[category] = wrapped

    def has_data_key(self, category: str) -> bool:
        return category in self._deks

    def wrapped_keys(self) -> dict[str, bytes]:
        """Wrapped DEKs by category (safe to store; useless without the KEK)."""
        return dict(self._wrapped)

    # -- fields ----------------------------------------------------------

    def encrypt(self, category: str, plaintext: bytes | str, associated_data: bytes | str) -> bytes:
        """Encrypt ``plaintext`` with the category DEK, bound to ``associated_data``.

        Use :func:`aad` for ``associated_data``. Raises
        :class:`KeyUnavailableError` if the category has no DEK loaded.
        """
        dek = self._deks.get(category)
        if dek is None:
            raise KeyUnavailableError(f"no data key loaded for category {category!r}")
        return _seal(dek, _to_bytes(plaintext, "plaintext"), _to_bytes(associated_data, "associated_data"))

    def decrypt(self, category: str, ciphertext: bytes, associated_data: bytes | str) -> bytes:
        """Return the plaintext, or raise :class:`DecryptionError` (no data returned)."""
        dek = self._deks.get(category)
        if dek is None or not isinstance(ciphertext, (bytes, bytearray, memoryview)):
            raise DecryptionError()
        try:
            associated = _to_bytes(associated_data, "associated_data")
        except TypeError:
            raise DecryptionError() from None
        return _open(dek, bytes(ciphertext), associated)

    def decrypt_text(self, category: str, ciphertext: bytes, associated_data: bytes | str) -> str:
        """:meth:`decrypt` and decode UTF-8; invalid UTF-8 is a :class:`DecryptionError`."""
        data = self.decrypt(category, ciphertext, associated_data)
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            pass
        raise DecryptionError()


# -- blind index ---------------------------------------------------------


def normalise_email(email: str) -> str:
    """Trim leading/trailing whitespace and casefold (Req 13.3)."""
    return email.strip().casefold()


def blind_index(email: str, key: bytes | str | object | None = None) -> str:
    """HMAC-SHA256(index key, normalised email) as 64 lowercase hex chars.

    ``key`` defaults to ``LUIM_INDEX_KEY`` (or ``DDI_INDEX_KEY``) from the environment
    and is used as the HMAC key as-is (UTF-8 bytes); a missing or short key raises
    :class:`KeyUnavailableError`.
    """
    if key is None:
        key = read(os.environ, "INDEX_KEY")
    hmac_key = _secret_bytes(key, _INDEX_KEY_LABEL)
    return hmac.new(hmac_key, normalise_email(email).encode("utf-8"), hashlib.sha256).hexdigest()
