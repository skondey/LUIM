"""Async repository for voice profiles (``voice_profiles`` <-> :class:`VoiceProfile`).

Every write is validated through the domain model, so the consent rules in
:mod:`ddi_ai.models.voice` hold for stored rows: a profile cannot become
``active`` without a signed, live-verified, unexpired consent record.

Revocation (Req 8.5 / 11.14) is terminal: status becomes ``revoked``,
``revoked_at`` is set (on the profile and its consent record) and the
biometric data is purged: ``embedding_ct``, the legacy ``embedding`` and
``provider_voice_id`` become NULL. A revoked profile cannot be edited or
re-activated; enroll a new version. Revocation never needs the voice key.

Embedding encryption (Req 16.3, 16.9; :mod:`ddi_ai.voice_engine.encryption`)
    * Writes: a profile's ``embedding`` is stored only as AES-256-GCM
      ciphertext in ``embedding_ct`` (``voice`` data key, AAD
      ``voice_profiles.embedding_ct.<id>``) and the plaintext column is set to
      NULL. Without the key the write is refused with
      :class:`~ddi_ai.voice_engine.encryption.VoiceDataUnavailable`; nothing is
      written in plaintext. ``embedding=None`` leaves the stored embedding
      unchanged (only :meth:`VoiceRepository.revoke` purges it), so a profile
      read without the key can still be updated without losing it.
    * Reads with a ``cipher``: ``embedding_ct`` is decrypted; a missing key or
      failed decryption raises ``VoiceDataUnavailable`` (fail closed).
    * Reads without a ``cipher`` (CLI listing, orchestrator lookups that never
      need the vector): an encrypted embedding is not loaded (``None``).
    * Legacy: rows with ``embedding_ct`` NULL still return the plaintext
      ``embedding`` column until ``ddi-ai security migrate-pii`` encrypts it.
    * Similarity is computed in-app after decryption (:meth:`VoiceRepository.similarity`),
      never with pgvector on plaintext.

Transactions: the repository only flushes; the caller commits.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from ddi_ai.db.tables import VoiceProfile as VoiceProfileRow
from ddi_ai.models.base import utc_now
from ddi_ai.models.voice import VoiceProfile, VoiceProfileStatus
from ddi_ai.storage._db import guarded_write, revalidate
from ddi_ai.storage.errors import NotFoundError
from ddi_ai.voice_engine.encryption import VoiceCipher, cosine_similarity


def row_embedding(row: VoiceProfileRow, cipher: VoiceCipher | None) -> list[float] | None:
    """The row's embedding: decrypted ``embedding_ct``, else the legacy plaintext column.

    With ``cipher=None`` an encrypted embedding is not loaded (``None``).
    Raises ``VoiceDataUnavailable`` when ``cipher`` is given and the key is
    missing or decryption fails.
    """
    if row.embedding_ct is not None:
        if cipher is None:
            return None
        return cipher.decrypt_embedding(row.id, row.embedding_ct)
    if row.embedding is not None:
        return [float(x) for x in row.embedding]  # legacy plaintext (before migrate-pii)
    return None


def _to_domain(row: VoiceProfileRow, cipher: VoiceCipher | None = None, *, load_embedding: bool = True) -> VoiceProfile:
    return VoiceProfile.model_validate(
        {
            "id": row.id,
            "owner_id": row.owner_id,
            "name": row.name,
            "language": row.language,
            "style": row.style,
            "provider": row.provider,
            "provider_voice_id": row.provider_voice_id,
            "status": row.status,
            "version": row.version,
            "quality_score": row.quality_score,
            "consent": row.consent,
            "embedding": row_embedding(row, cipher) if load_embedding else None,
            "revoked_at": row.revoked_at,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }
    )


def _apply(
    row: VoiceProfileRow, profile: VoiceProfile, cipher: VoiceCipher | None = None, *, purge_embedding: bool = False
) -> None:
    """Copy ``profile`` onto ``row``. The embedding is encrypted before any column changes."""
    embedding_ct: bytes | None = None
    if profile.embedding is not None and not purge_embedding:
        # Raises VoiceDataUnavailable without a key, before the row is touched.
        embedding_ct = (cipher or VoiceCipher(None)).encrypt_embedding(profile.id, profile.embedding)
    row.owner_id = profile.owner_id
    row.name = profile.name
    row.language = profile.language
    row.style = profile.style
    row.provider = profile.provider
    row.provider_voice_id = profile.provider_voice_id
    row.status = profile.status
    row.version = profile.version
    row.quality_score = profile.quality_score
    row.consent = None if profile.consent is None else profile.consent.to_dict()
    if purge_embedding:
        row.embedding_ct = None
        row.embedding = None
    elif embedding_ct is not None:
        row.embedding_ct = embedding_ct
        row.embedding = None  # never keep a plaintext copy next to the ciphertext
    # else: embedding not given -> stored embedding unchanged
    row.revoked_at = profile.revoked_at
    row.created_at = profile.created_at
    row.updated_at = profile.updated_at  # explicit, so ORM onupdate never expires it


def _conflict_message(profile: VoiceProfile) -> str:
    return (
        f"voice profile {profile.name!r} version {profile.version} "
        f"already exists for owner {profile.owner_id!r}"
    )


class VoiceRepository:
    """``cipher``: the ``voice`` key for embeddings (see the module docstring); None = no key."""

    def __init__(self, session: AsyncSession, cipher: VoiceCipher | None = None) -> None:
        self._session = session
        self._cipher = cipher

    # -- internals ------------------------------------------------------------

    def _domain(self, row: VoiceProfileRow) -> VoiceProfile:
        return _to_domain(row, self._cipher)

    async def _row(self, profile_id: uuid.UUID) -> VoiceProfileRow | None:
        return await self._session.get(VoiceProfileRow, profile_id, populate_existing=True)

    async def _require_row(self, profile_id: uuid.UUID) -> VoiceProfileRow:
        row = await self._row(profile_id)
        if row is None:
            raise NotFoundError(f"voice profile {profile_id} not found")
        return row

    async def _all(self, stmt: Select[tuple[VoiceProfileRow]]) -> list[VoiceProfile]:
        result = await self._session.execute(stmt.execution_options(populate_existing=True))
        return [self._domain(row) for row in result.scalars()]

    async def _write(
        self, row: VoiceProfileRow, profile: VoiceProfile, *, add: bool = False, purge_embedding: bool = False
    ) -> VoiceProfile:
        async with guarded_write(self._session, _conflict_message(profile)):
            _apply(row, profile, self._cipher, purge_embedding=purge_embedding)
            if add:
                self._session.add(row)
        return self._domain(row)

    @staticmethod
    def _ensure_mutable(row: VoiceProfileRow) -> None:
        if row.status == "revoked":
            raise ValueError(
                f"voice profile {row.id} is revoked and cannot be changed; enroll a new version"
            )

    # -- commands -------------------------------------------------------------

    async def create(self, profile: VoiceProfile) -> VoiceProfile:
        """Insert a profile. Duplicate (owner_id, name, version) -> ConflictError."""
        profile = revalidate(profile, id=profile.id or uuid.uuid4())
        return await self._write(VoiceProfileRow(id=profile.id), profile, add=True)

    async def update(self, profile: VoiceProfile) -> VoiceProfile:
        """Replace a stored profile; ``created_at`` kept, ``updated_at`` set to now.

        ``embedding=None`` keeps the stored embedding. Use :meth:`revoke` to
        revoke (it purges biometric data).
        """
        if profile.id is None:
            raise ValueError("cannot update a voice profile without an id")
        row = await self._require_row(profile.id)
        self._ensure_mutable(row)
        if profile.status == "revoked":
            raise ValueError("use revoke() to revoke a voice profile")
        updated = revalidate(profile, created_at=row.created_at, updated_at=utc_now())
        return await self._write(row, updated)

    async def set_status(
        self, profile_id: uuid.UUID, status: VoiceProfileStatus
    ) -> VoiceProfile:
        """Change status, validated by the domain model.

        Activating without valid, verified consent raises
        ``pydantic.ValidationError``. ``"revoked"`` delegates to :meth:`revoke`.
        The stored embedding is not re-encrypted.
        """
        if status == "revoked":
            return await self.revoke(profile_id)
        row = await self._require_row(profile_id)
        self._ensure_mutable(row)
        current = _to_domain(row, load_embedding=False)  # embedding unchanged
        updated = revalidate(current, status=status, updated_at=utc_now())
        return await self._write(row, updated)

    async def revoke(self, profile_id: uuid.UUID) -> VoiceProfile:
        """Revoke consent and purge the embedding and provider voice id (idempotent, no key needed)."""
        row = await self._require_row(profile_id)
        current = _to_domain(row, load_embedding=False)
        now = utc_now()
        revoked_at = current.revoked_at or now
        consent = current.consent
        if consent is not None and consent.revoked_at is None:
            consent = revalidate(consent, revoked_at=max(revoked_at, consent.signed_at))
        updated = revalidate(
            current,
            status="revoked",
            revoked_at=revoked_at,
            updated_at=now,
            consent=consent,
            embedding=None,
            provider_voice_id=None,
        )
        return await self._write(row, updated, purge_embedding=True)

    async def delete(self, profile_id: uuid.UUID) -> None:
        """Hard delete. Courses using the profile keep existing with voice_profile_id NULL."""
        row = await self._require_row(profile_id)
        await self._session.delete(row)
        await self._session.flush()

    # -- queries --------------------------------------------------------------

    async def get(self, profile_id: uuid.UUID) -> VoiceProfile | None:
        row = await self._row(profile_id)
        return None if row is None else self._domain(row)

    async def embedding(self, profile_id: uuid.UUID) -> list[float] | None:
        """The decrypted embedding (or legacy plaintext); None when the profile has none.

        Raises ``VoiceDataUnavailable`` if it is encrypted and the key is
        missing (also when the repository has no cipher) or decryption fails.
        """
        row = await self._require_row(profile_id)
        return row_embedding(row, self._cipher or VoiceCipher(None))

    async def similarity(self, profile_id: uuid.UUID, vector: Sequence[float]) -> float | None:
        """Cosine similarity of ``vector`` to the stored embedding, computed in-app after decryption."""
        stored = await self.embedding(profile_id)
        return None if stored is None else cosine_similarity(stored, vector)

    async def list_by_owner(self, owner_id: str) -> Sequence[VoiceProfile]:
        stmt = (
            select(VoiceProfileRow)
            .where(VoiceProfileRow.owner_id == owner_id)
            .order_by(VoiceProfileRow.name, VoiceProfileRow.version)
        )
        return await self._all(stmt)

    async def list_active(self, owner_id: str | None = None) -> Sequence[VoiceProfile]:
        """Profiles with status ``active``, optionally for one owner.

        Status only: consent expiry is time-dependent, so callers that are about
        to synthesize audio must still check :meth:`VoiceProfile.is_usable`.
        """
        stmt = select(VoiceProfileRow).where(VoiceProfileRow.status == "active")
        if owner_id is not None:
            stmt = stmt.where(VoiceProfileRow.owner_id == owner_id)
        stmt = stmt.order_by(VoiceProfileRow.owner_id, VoiceProfileRow.name, VoiceProfileRow.version)
        return await self._all(stmt)

    async def find_by_provider_voice(self, provider: str, provider_voice_id: str) -> Sequence[VoiceProfile]:
        """Profiles (any owner, any status) backed by ``provider_voice_id`` at ``provider``."""
        stmt = (
            select(VoiceProfileRow)
            .where(VoiceProfileRow.provider == provider, VoiceProfileRow.provider_voice_id == provider_voice_id)
            .order_by(VoiceProfileRow.owner_id, VoiceProfileRow.name, VoiceProfileRow.version)
        )
        return await self._all(stmt)

    async def list_all(self) -> Sequence[VoiceProfile]:
        """Every profile in any status (``ddi list voices --all``)."""
        stmt = select(VoiceProfileRow).order_by(
            VoiceProfileRow.owner_id, VoiceProfileRow.name, VoiceProfileRow.version
        )
        return await self._all(stmt)
