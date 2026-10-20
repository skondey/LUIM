"""Application-level encryption of voice recordings and embeddings (Req 16.3, 16.9).

Both use the ``voice`` data key of :class:`~ddi_ai.security.crypto.Envelope`
(AES-256-GCM, a DEK wrapped by the KEK ``DDI_DATA_KEK``; the KEK never sits in
Postgres, storage or backups).

Recordings (file storage)
    Every enrollment sample, upload clip and verification clip is written as
    ``<key>.enc`` (for example ``voice/profiles/<id>/enrollment/01-p00.wav.enc``)
    holding the Envelope blob of the WAV bytes. AAD is
    :func:`recording_aad` = ``storage.voice_recording.<logical key>`` where the
    logical key is the stored key without ``.enc``, so a file copied to another
    path does not decrypt. :class:`VoiceVault` wraps a
    :class:`~ddi_ai.storage.files.FileStorage` with this layout.

Embeddings (``voice_profiles.embedding_ct``, migration 0010)
    The vector is packed as little-endian float64 (:func:`pack_embedding`) and
    encrypted with AAD :func:`embedding_aad` = ``voice_profiles.embedding_ct.<id>``.
    Similarity is computed in the application after decryption
    (:func:`cosine_similarity`), not by pgvector on plaintext.

Backward compatibility (until ``ddi-ai security migrate-pii`` has run)
    Legacy plaintext recordings (``*.wav`` without ``.enc``) and the legacy
    plaintext ``voice_profiles.embedding`` column (when ``embedding_ct`` is
    NULL) are still *read*. Nothing is ever *written* in plaintext: writes
    without the key are refused, and any write of an embedding clears the
    plaintext column.

Failures (Req 16.9)
    A missing KEK or ``voice`` DEK, or any decryption failure, raises
    :class:`VoiceDataUnavailable` (error code ``voice_data_unavailable``)
    *before* anything is written, so stored data stays unchanged. The API turns
    it into 503 ``voice_data_unavailable`` and an Audit_Log entry
    (:mod:`ddi_ai.api.voice_data`). The exception carries no plaintext, key or
    ciphertext.
"""

from __future__ import annotations

import logging
import math
import struct
import uuid
from collections.abc import Callable, Sequence
from typing import Any, Literal

from ddi_ai.security.audit import AuditEntry
from ddi_ai.security.crypto import (
    MIN_SECRET_LENGTH,
    DecryptionError,
    Envelope,
    KeyUnavailableError,
    aad,
)
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

VOICE_CATEGORY = "voice"  # Envelope data key for recordings and embeddings
ENC_SUFFIX = ".enc"
VOICE_DATA_UNAVAILABLE = "voice_data_unavailable"  # API error code (design: 503)
ACTION_VOICE_DATA_UNAVAILABLE = "voice.data_unavailable"  # Audit_Log action

RECORDING_TABLE, RECORDING_COLUMN = "storage", "voice_recording"
EMBEDDING_TABLE, EMBEDDING_COLUMN = "voice_profiles", "embedding_ct"

Reason = Literal["key_unavailable", "decrypt_failed"]

_FLOAT = struct.Struct("<d")


# ------------------------------------------------------------------ errors


class VoiceDataUnavailable(Exception):
    """The voice key is missing or decryption failed; the operation was refused.

    ``operation`` names what was refused (``store_recording``, ``read_recording``,
    ``store_embedding``, ``read_embedding``), ``target`` the profile id or
    storage key (no voice content), ``reason`` is ``key_unavailable`` or
    ``decrypt_failed``. The message is fixed.
    """

    code = VOICE_DATA_UNAVAILABLE

    def __init__(
        self,
        operation: str,
        *,
        reason: Reason,
        target: str | None = None,
        actor_id: str | None = None,
    ) -> None:
        super().__init__("voice data is unavailable")
        self.operation = operation
        self.reason: Reason = reason
        self.target = target
        self.actor_id = actor_id

    def audit_entry(self, actor_id: str | None = None, *, source_ip: str | None = None) -> AuditEntry:
        """Audit_Log entry for this refusal (Req 16.9). ``actor_id=None`` is recorded as anonymous."""
        target = self.target
        if target is not None and len(target) > 64:  # audit_log.target_id is VARCHAR(64)
            target = target[-64:]
        return AuditEntry(
            action=ACTION_VOICE_DATA_UNAVAILABLE,
            outcome="failure",
            actor_id=actor_id or self.actor_id,
            target_id=target or None,
            source_ip=source_ip,
            details={"code": VOICE_DATA_UNAVAILABLE, "operation": self.operation, "reason": self.reason},
        )


# --------------------------------------------------------------- key layout


def is_encrypted_key(key: str) -> bool:
    return key.endswith(ENC_SUFFIX)


def encrypted_key(key: str) -> str:
    """``key`` with the ``.enc`` suffix (unchanged if it already has it)."""
    return key if is_encrypted_key(key) else key + ENC_SUFFIX


def plain_key(key: str) -> str:
    """The logical key: ``key`` without the ``.enc`` suffix."""
    return key[: -len(ENC_SUFFIX)] if is_encrypted_key(key) else key


def recording_aad(key: str) -> bytes:
    """AAD of a stored recording: ``storage.voice_recording.<logical key>``."""
    return aad(RECORDING_TABLE, RECORDING_COLUMN, plain_key(key))


def embedding_aad(profile_id: uuid.UUID | str) -> bytes:
    """AAD of ``voice_profiles.embedding_ct``: ``voice_profiles.embedding_ct.<id>``."""
    return aad(EMBEDDING_TABLE, EMBEDDING_COLUMN, profile_id)


# --------------------------------------------------------------- embeddings


def pack_embedding(vector: Sequence[float]) -> bytes:
    """Little-endian float64 array (exact round trip of Python floats)."""
    return b"".join(_FLOAT.pack(float(x)) for x in vector)


def unpack_embedding(data: bytes) -> list[float]:
    if len(data) % _FLOAT.size:
        raise ValueError("embedding payload length is not a multiple of 8")
    return [v for (v,) in _FLOAT.iter_unpack(data)]


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity of two equal-length vectors (0.0 when either is all zeros)."""
    if len(a) != len(b):
        raise ValueError(f"vectors differ in length: {len(a)} != {len(b)}")
    dot = sum(float(x) * float(y) for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(float(x) * float(x) for x in a))
    nb = math.sqrt(sum(float(y) * float(y) for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


# ------------------------------------------------------------------- cipher


class VoiceCipher:
    """Encrypt/decrypt voice data with the ``voice`` DEK; failures raise :class:`VoiceDataUnavailable`.

    ``envelope=None`` (no KEK configured) or an envelope without the ``voice``
    data key means every encrypt and every decrypt is refused with reason
    ``key_unavailable``.
    """

    def __init__(self, envelope: Envelope | None) -> None:
        self.envelope = envelope

    def __repr__(self) -> str:  # never show key material
        return f"VoiceCipher(available={self.available})"

    @property
    def available(self) -> bool:
        return self.envelope is not None and self.envelope.has_data_key(VOICE_CATEGORY)

    def require_key(self, operation: str, *, target: str | None = None, actor_id: str | None = None) -> Envelope:
        if self.envelope is None or not self.envelope.has_data_key(VOICE_CATEGORY):
            raise VoiceDataUnavailable(operation, reason="key_unavailable", target=target, actor_id=actor_id)
        return self.envelope

    def _encrypt(self, data: bytes, associated: bytes, operation: str, target: str, actor_id: str | None) -> bytes:
        envelope = self.require_key(operation, target=target, actor_id=actor_id)
        try:
            return envelope.encrypt(VOICE_CATEGORY, data, associated)
        except KeyUnavailableError:
            pass
        raise VoiceDataUnavailable(operation, reason="key_unavailable", target=target, actor_id=actor_id)

    def _decrypt(self, blob: bytes, associated: bytes, operation: str, target: str, actor_id: str | None) -> bytes:
        envelope = self.require_key(operation, target=target, actor_id=actor_id)
        try:
            return envelope.decrypt(VOICE_CATEGORY, blob, associated)
        except DecryptionError:
            pass
        # Outside the except block: no chained exception carrying details.
        raise VoiceDataUnavailable(operation, reason="decrypt_failed", target=target, actor_id=actor_id)

    # -- recordings

    def encrypt_recording(self, key: str, data: bytes, *, actor_id: str | None = None) -> bytes:
        return self._encrypt(bytes(data), recording_aad(key), "store_recording", plain_key(key), actor_id)

    def decrypt_recording(self, key: str, blob: bytes, *, actor_id: str | None = None) -> bytes:
        return self._decrypt(bytes(blob), recording_aad(key), "read_recording", plain_key(key), actor_id)

    # -- embeddings

    def encrypt_embedding(
        self, profile_id: uuid.UUID | str, vector: Sequence[float], *, actor_id: str | None = None
    ) -> bytes:
        return self._encrypt(
            pack_embedding(vector), embedding_aad(profile_id), "store_embedding", str(profile_id), actor_id
        )

    def decrypt_embedding(
        self, profile_id: uuid.UUID | str, blob: bytes, *, actor_id: str | None = None
    ) -> list[float]:
        data = self._decrypt(bytes(blob), embedding_aad(profile_id), "read_embedding", str(profile_id), actor_id)
        try:
            return unpack_embedding(data)
        except ValueError:
            pass
        raise VoiceDataUnavailable("read_embedding", reason="decrypt_failed", target=str(profile_id), actor_id=actor_id)


# -------------------------------------------------------------------- vault


class VoiceVault:
    """Voice recordings in file storage, encrypted as ``<key>.enc`` (Req 16.3).

    Keys passed in are logical keys (``.../01-p00.wav``); :meth:`save` returns
    the stored key (``.../01-p00.wav.enc``). :meth:`read` accepts either and
    falls back to a legacy plaintext file when no ``.enc`` exists.
    ``actor_id`` (see :meth:`bind`) is put on raised errors for the audit entry.
    """

    def __init__(
        self, storage: FileStorage, cipher: VoiceCipher | Envelope | None, *, actor_id: str | None = None
    ) -> None:
        self.storage = storage
        self.cipher = cipher if isinstance(cipher, VoiceCipher) else VoiceCipher(cipher)
        self.actor_id = actor_id

    def bind(self, actor_id: str | None) -> VoiceVault:
        """Record the caller for audit entries of refusals; returns ``self``."""
        self.actor_id = actor_id
        return self

    @property
    def available(self) -> bool:
        return self.cipher.available

    def require_key(self, operation: str = "store_recording", *, target: str | None = None) -> None:
        """Refuse early (before anything is stored) when the voice key is missing."""
        self.cipher.require_key(operation, target=target, actor_id=self.actor_id)

    def save(self, key: str, data: bytes) -> str:
        """Encrypt ``data`` and store it at ``<key>.enc``; return the stored key.

        The ciphertext is produced before the write, so a missing key writes
        nothing. A legacy plaintext file at ``key`` is removed afterwards.
        """
        logical = plain_key(key)
        blob = self.cipher.encrypt_recording(logical, data, actor_id=self.actor_id)
        stored = self.storage.save(encrypted_key(logical), blob)
        if self.storage.exists(logical):
            self.storage.delete(logical)
        return stored

    def _stored_key(self, key: str) -> str | None:
        if is_encrypted_key(key):
            return key if self.storage.exists(key) else None
        enc = encrypted_key(key)
        if self.storage.exists(enc):
            return enc
        return key if self.storage.exists(key) else None

    def exists(self, key: str) -> bool:
        return self._stored_key(key) is not None

    def read(self, key: str) -> bytes:
        """The plaintext recording. Raises ``FileNotFoundError`` when neither form exists."""
        stored = self._stored_key(key)
        if stored is None:
            raise FileNotFoundError(key)
        blob = self.storage.read_bytes(stored)
        if not is_encrypted_key(stored):
            return blob  # legacy plaintext, written before encryption (migrate-pii encrypts it)
        return self.cipher.decrypt_recording(stored, blob, actor_id=self.actor_id)

    def delete(self, key: str) -> bool:
        """Delete both the encrypted and any legacy plaintext copy."""
        logical = plain_key(key)
        deleted = self.storage.delete(encrypted_key(logical))
        return self.storage.delete(logical) or deleted

    def list(self, prefix: str, *, suffix: str | None = None) -> list[str]:
        """Stored keys under ``prefix`` (``.enc`` preferred over a plaintext twin), optionally by logical suffix."""
        out: dict[str, str] = {}
        for key in self.storage.list(prefix):
            logical = plain_key(key)
            if suffix is not None and not logical.endswith(suffix):
                continue
            if logical not in out or is_encrypted_key(key):
                out[logical] = key
        return [out[k] for k in sorted(out)]


# ------------------------------------------------------------ key loading


def _kek_text(kek: object) -> str | None:
    if kek is not None and hasattr(kek, "get_secret_value"):
        kek = kek.get_secret_value()
    return kek if isinstance(kek, str) else None


def kek_configured(kek: object) -> bool:
    text = _kek_text(kek)
    return text is not None and len(text) >= MIN_SECRET_LENGTH


async def load_voice_envelope(sessionmaker: Callable[[], Any], kek: object) -> Envelope:
    """Envelope for ``kek`` with the stored ``voice`` DEK, created and stored if absent.

    The wrapped DEK lives in ``encryption_keys`` (useless without the KEK).
    Raises :class:`KeyUnavailableError` for a missing/short KEK and
    :class:`DecryptionError` if the stored DEK does not unwrap under it.
    """
    from sqlalchemy import select
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from ddi_ai.db.tables import EncryptionKey

    keys = EncryptionKey.__table__

    async def stored() -> dict[str, bytes]:
        async with sessionmaker() as session:
            rows = (
                await session.execute(
                    select(keys.c.category, keys.c.wrapped_dek).where(keys.c.category == VOICE_CATEGORY)
                )
            ).all()
        return {row[0]: bytes(row[1]) for row in rows}

    envelope = Envelope(kek, await stored())
    if envelope.has_data_key(VOICE_CATEGORY):
        return envelope
    wrapped = envelope.create_data_key(VOICE_CATEGORY)
    async with sessionmaker() as session:
        await session.execute(
            pg_insert(keys)
            .values(category=VOICE_CATEGORY, wrapped_dek=wrapped, kek_version=envelope.kek_version)
            .on_conflict_do_nothing(index_elements=[keys.c.category])
        )
        await session.commit()
    logger.info("created the %r data key", VOICE_CATEGORY)
    return Envelope(kek, await stored())  # another process may have stored its key first


__all__ = [
    "ACTION_VOICE_DATA_UNAVAILABLE",
    "ENC_SUFFIX",
    "VOICE_CATEGORY",
    "VOICE_DATA_UNAVAILABLE",
    "VoiceCipher",
    "VoiceDataUnavailable",
    "VoiceVault",
    "cosine_similarity",
    "embedding_aad",
    "encrypted_key",
    "is_encrypted_key",
    "kek_configured",
    "load_voice_envelope",
    "pack_embedding",
    "plain_key",
    "recording_aad",
    "unpack_embedding",
]
