"""Consent and voice-profile stores used by the voice API (task 11.4) and EXECUTE (task 13.3).

* :class:`FileConsentStore` keeps each signed consent in file storage:
  ``voice/consents/<id>/consent.json`` (the :class:`ConsentRecord` plus the raw
  form fields that are not part of the model) and ``voice/consents/<id>/signature.png``.
  There is no consent table yet; once a profile is enrolled the record is also
  embedded in ``voice_profiles.consent`` (the existing schema).
* :class:`VoiceProfileStore` is the async protocol the API depends on.
  :class:`SqlVoiceProfileStore` wraps :class:`VoiceRepository` (one session and
  commit per call); :class:`InMemoryVoiceProfileStore` is for tests and for
  running the API without Postgres.
* :class:`VerificationChallengeStore` holds live-verification challenges
  (Req 11.2): :class:`SqlVerificationChallengeStore` (table
  ``voice_verification_challenges``, migration 0004) and
  :class:`InMemoryVerificationChallengeStore` (tests; single process only).
* :func:`revoke_voice_profile` revokes a profile and purges its biometric data:
  embedding and provider voice id (store), enrollment samples and verification
  clips (file storage) and its challenges.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, TypeVar, runtime_checkable

from ddi_ai.models.base import utc_now
from ddi_ai.models.voice import (
    ConsentRecord,
    LiveVerification,
    SelfAttestation,
    VerificationChallenge,
    VoiceProfile,
)
from ddi_ai.storage.errors import ConflictError, NotFoundError
from ddi_ai.storage.files import FileStorage

CONSENT_PREFIX = "voice/consents"
CONSENT_SCHEMA_VERSION = 1
PROFILE_PREFIX = "voice/profiles"

T = TypeVar("T")


def _as_uuid(value: uuid.UUID | str) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


def consent_prefix(consent_id: uuid.UUID) -> str:
    return f"{CONSENT_PREFIX}/{consent_id}"


def consent_keys(consent_id: uuid.UUID) -> tuple[str, str]:
    """``(record json key, signature png key)``."""
    prefix = consent_prefix(consent_id)
    return f"{prefix}/consent.json", f"{prefix}/signature.png"


# ------------------------------------------------------------------ consents


@dataclass(frozen=True)
class StoredConsent:
    record: ConsentRecord
    signature_key: str | None = None
    form: dict[str, Any] = field(default_factory=dict)

    @property
    def id(self) -> uuid.UUID:
        assert self.record.id is not None  # always set by the store
        return self.record.id


class FileConsentStore:
    """Consent records as JSON in file storage (no DB needed)."""

    def __init__(self, storage: FileStorage) -> None:
        self.storage = storage

    def save(
        self,
        record: ConsentRecord,
        *,
        signature_png: bytes | None = None,
        form: Mapping[str, Any] | None = None,
    ) -> StoredConsent:
        if record.id is None:
            record = ConsentRecord.model_validate({**record.model_dump(), "id": uuid.uuid4()})
        json_key, png_key = consent_keys(record.id)  # type: ignore[arg-type]
        signature_key = None
        if signature_png is not None:
            signature_key = self.storage.save(png_key, signature_png)
        elif self.storage.exists(png_key):
            signature_key = png_key
        stored = StoredConsent(record=record, signature_key=signature_key, form=dict(form or {}))
        self._write(stored)
        return stored

    def _write(self, stored: StoredConsent) -> None:
        json_key, _ = consent_keys(stored.id)
        doc = {
            "schema_version": CONSENT_SCHEMA_VERSION,
            "record": stored.record.to_dict(),
            "signature_key": stored.signature_key,
            "form": stored.form,
        }
        self.storage.save(json_key, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))

    def get(self, consent_id: uuid.UUID | str) -> StoredConsent | None:
        cid = _as_uuid(consent_id)
        if cid is None:
            return None
        json_key, _ = consent_keys(cid)
        if not self.storage.exists(json_key):
            return None
        doc = json.loads(self.storage.read_bytes(json_key))
        return StoredConsent(
            record=ConsentRecord.from_dict(doc["record"]),
            signature_key=doc.get("signature_key"),
            form=dict(doc.get("form") or {}),
        )

    def list_consents(self, speaker_id: str | None = None) -> list[StoredConsent]:
        """Every stored consent (optionally one speaker's), newest ``signed_at`` first.

        Scans ``voice/consents/*/consent.json``; unreadable or invalid files are skipped.
        """
        out: list[StoredConsent] = []
        for key in self.storage.list(CONSENT_PREFIX):
            parts = key.split("/")
            if len(parts) != 4 or parts[-1] != "consent.json":
                continue
            try:
                stored = self.get(parts[2])
            except (ValueError, KeyError, TypeError, OSError):  # corrupt file: not a usable consent
                continue
            if stored is None:
                continue
            if speaker_id is not None and stored.record.speaker_id != speaker_id:
                continue
            out.append(stored)
        out.sort(key=lambda s: s.record.signed_at, reverse=True)
        return out

    def link_profile(self, consent_id: uuid.UUID, profile_id: uuid.UUID) -> StoredConsent:
        """Bind the consent to a voice profile. A consent serves exactly one profile."""
        stored = self.get(consent_id)
        if stored is None:
            raise NotFoundError(f"consent {consent_id} not found")
        current = stored.record.voice_profile_id
        if current is not None and current != profile_id:
            raise ConflictError(f"consent {consent_id} is already linked to voice profile {current}")
        record = ConsentRecord.model_validate({**stored.record.model_dump(), "voice_profile_id": profile_id})
        updated = StoredConsent(record=record, signature_key=stored.signature_key, form=stored.form)
        self._write(updated)
        return updated

    def set_verification(self, consent_id: uuid.UUID, verification: LiveVerification) -> StoredConsent | None:
        """Record a live-verification result (Req 11.2). Returns None when the consent file is gone."""
        stored = self.get(consent_id)
        if stored is None:
            return None
        record = ConsentRecord.model_validate({**stored.record.model_dump(), "verification": verification})
        updated = StoredConsent(record=record, signature_key=stored.signature_key, form=stored.form)
        self._write(updated)
        return updated

    def set_attestation(
        self, consent_id: uuid.UUID, attestation: SelfAttestation, *, profile_id: uuid.UUID | None = None
    ) -> StoredConsent | None:
        """Record the speaker's self-attestation (bugfix Req 2.4). Returns None when the consent file is gone.

        Besides the record's ``attestation``, an entry is appended to ``form["audit"]``
        (event, user id, profile id, consent id, text, UTC timestamp) so the consent
        file keeps the full trail.
        """
        stored = self.get(consent_id)
        if stored is None:
            return None
        record = ConsentRecord.model_validate({**stored.record.model_dump(), "attestation": attestation})
        form = dict(stored.form)
        audit = list(form.get("audit") or [])
        audit.append(
            {
                "event": "self_attestation",
                "user_id": attestation.attested_by,
                "profile_id": None if profile_id is None else str(profile_id),
                "consent_id": str(consent_id),
                "text": attestation.text,
                "at": attestation.attested_at.isoformat(),
            }
        )
        form["audit"] = audit
        updated = StoredConsent(record=record, signature_key=stored.signature_key, form=form)
        self._write(updated)
        return updated

    def revoke(
        self, consent_id: uuid.UUID, *, at: datetime | None = None, by: str | None = None, reason: str = "revoked"
    ) -> StoredConsent | None:
        """Set ``revoked_at`` (idempotent; an earlier revocation is kept) and append an audit entry.

        Returns None when the consent file is gone.
        """
        stored = self.get(consent_id)
        if stored is None:
            return None
        if stored.record.revoked_at is not None:
            return stored
        when = max(at or utc_now(), stored.record.signed_at)
        record = ConsentRecord.model_validate({**stored.record.model_dump(), "revoked_at": when})
        form = dict(stored.form)
        form["audit"] = [
            *(form.get("audit") or []),
            {"event": reason, "user_id": by, "consent_id": str(consent_id), "at": when.isoformat()},
        ]
        updated = StoredConsent(record=record, signature_key=stored.signature_key, form=form)
        self._write(updated)
        return updated


# ------------------------------------------------------------------ profiles


@runtime_checkable
class VoiceProfileStore(Protocol):
    async def create(self, profile: VoiceProfile) -> VoiceProfile: ...

    async def get(self, profile_id: uuid.UUID) -> VoiceProfile | None: ...

    async def list_by_owner(self, owner_id: str) -> Sequence[VoiceProfile]: ...

    async def update(self, profile: VoiceProfile) -> VoiceProfile: ...

    async def revoke(self, profile_id: uuid.UUID) -> VoiceProfile: ...

    async def delete(self, profile_id: uuid.UUID) -> None:
        """Hard delete (any status). Raises :class:`NotFoundError` for an unknown id."""
        ...

    async def find_by_provider_voice(self, provider: str, provider_voice_id: str) -> Sequence[VoiceProfile]:
        """Profiles (any owner, any status) backed by ``provider_voice_id`` at ``provider``."""
        ...


def _validate(model: VoiceProfile, **changes: Any) -> VoiceProfile:
    return VoiceProfile.model_validate({**model.model_dump(), **changes})


class InMemoryVoiceProfileStore:
    """Dict-backed store with the repository's rules: uniqueness (owner, name, version),
    validated updates, terminal revocation that purges the embedding and provider voice id."""

    def __init__(self) -> None:
        self.profiles: dict[uuid.UUID, VoiceProfile] = {}

    async def update(self, profile: VoiceProfile) -> VoiceProfile:
        if profile.id is None:
            raise ValueError("cannot update a voice profile without an id")
        current = self.profiles.get(profile.id)
        if current is None:
            raise NotFoundError(f"voice profile {profile.id} not found")
        if current.status == "revoked":
            raise ValueError(f"voice profile {profile.id} is revoked and cannot be changed; enroll a new version")
        if profile.status == "revoked":
            raise ValueError("use revoke() to revoke a voice profile")
        stored = _validate(profile, created_at=current.created_at, updated_at=utc_now())
        self.profiles[profile.id] = stored
        return stored

    async def revoke(self, profile_id: uuid.UUID) -> VoiceProfile:
        current = self.profiles.get(profile_id)
        if current is None:
            raise NotFoundError(f"voice profile {profile_id} not found")
        now = utc_now()
        revoked_at = current.revoked_at or now
        consent = current.consent
        if consent is not None and consent.revoked_at is None:
            consent = ConsentRecord.model_validate(
                {**consent.model_dump(), "revoked_at": max(revoked_at, consent.signed_at)}
            )
        stored = _validate(
            current, status="revoked", revoked_at=revoked_at, updated_at=now, consent=consent,
            embedding=None, provider_voice_id=None,
        )
        self.profiles[profile_id] = stored
        return stored

    async def delete(self, profile_id: uuid.UUID) -> None:
        if self.profiles.pop(profile_id, None) is None:
            raise NotFoundError(f"voice profile {profile_id} not found")

    async def create(self, profile: VoiceProfile) -> VoiceProfile:
        pid = profile.id or uuid.uuid4()
        key = (profile.owner_id, profile.name, profile.version)
        if any((p.owner_id, p.name, p.version) == key for p in self.profiles.values()):
            raise ConflictError(
                f"voice profile {profile.name!r} version {profile.version} already exists for owner {profile.owner_id!r}"
            )
        stored = VoiceProfile.model_validate({**profile.model_dump(), "id": pid})
        self.profiles[pid] = stored
        return stored

    async def get(self, profile_id: uuid.UUID) -> VoiceProfile | None:
        return self.profiles.get(profile_id)

    async def list_by_owner(self, owner_id: str) -> Sequence[VoiceProfile]:
        return sorted(
            (p for p in self.profiles.values() if p.owner_id == owner_id), key=lambda p: (p.name, p.version)
        )

    async def find_by_provider_voice(self, provider: str, provider_voice_id: str) -> Sequence[VoiceProfile]:
        return [
            p for p in self.profiles.values()
            if p.provider == provider and p.provider_voice_id == provider_voice_id
        ]


class SqlVoiceProfileStore:
    """Postgres via :class:`~ddi_ai.storage.voice_repository.VoiceRepository`; commits per call.

    ``cipher`` (:class:`~ddi_ai.voice_engine.encryption.VoiceCipher`) encrypts and
    decrypts ``embedding_ct``; without one, encrypted embeddings are not loaded
    and embedding writes are refused (see the repository docstring). A refused
    call raises ``VoiceDataUnavailable`` before the commit, so nothing changes.
    """

    def __init__(self, sessionmaker: Callable[[], Any] | None = None, *, cipher: Any = None) -> None:
        self._sessionmaker = sessionmaker
        self._cipher = cipher

    def with_cipher(self, cipher: Any) -> SqlVoiceProfileStore:
        """The same database with ``cipher`` (the session factory is shared)."""
        return SqlVoiceProfileStore(self._sessionmaker, cipher=cipher)

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    async def _run(self, fn: Callable[[Any], Awaitable[T]], *, commit: bool) -> T:
        from ddi_ai.storage.voice_repository import VoiceRepository

        async with self._maker()() as session:
            result = await fn(VoiceRepository(session, cipher=self._cipher))
            if commit:
                await session.commit()
            return result

    async def create(self, profile: VoiceProfile) -> VoiceProfile:
        return await self._run(lambda repo: repo.create(profile), commit=True)

    async def get(self, profile_id: uuid.UUID) -> VoiceProfile | None:
        return await self._run(lambda repo: repo.get(profile_id), commit=False)

    async def list_by_owner(self, owner_id: str) -> Sequence[VoiceProfile]:
        return await self._run(lambda repo: repo.list_by_owner(owner_id), commit=False)

    async def find_by_provider_voice(self, provider: str, provider_voice_id: str) -> Sequence[VoiceProfile]:
        return await self._run(lambda repo: repo.find_by_provider_voice(provider, provider_voice_id), commit=False)

    async def update(self, profile: VoiceProfile) -> VoiceProfile:
        return await self._run(lambda repo: repo.update(profile), commit=True)

    async def revoke(self, profile_id: uuid.UUID) -> VoiceProfile:
        return await self._run(lambda repo: repo.revoke(profile_id), commit=True)

    async def delete(self, profile_id: uuid.UUID) -> None:
        """Hard delete; courses keep existing with ``voice_profile_id`` NULL (see the repository)."""
        await self._run(lambda repo: repo.delete(profile_id), commit=True)

    async def similarity(self, profile_id: uuid.UUID, vector: Sequence[float]) -> float | None:
        """Cosine similarity to the stored embedding, computed in-app after decryption."""
        return await self._run(lambda repo: repo.similarity(profile_id, vector), commit=False)


# ------------------------------------------------------- verification challenges


@runtime_checkable
class VerificationChallengeStore(Protocol):
    """Live-verification challenges (Req 11.2). Attempt counting must be atomic."""

    async def create(self, challenge: VerificationChallenge) -> VerificationChallenge: ...

    async def get(self, challenge_id: uuid.UUID) -> VerificationChallenge | None: ...

    async def count_since(self, profile_id: uuid.UUID, since: datetime) -> int:
        """Challenges issued for ``profile_id`` at or after ``since`` (issue rate limit)."""
        ...

    async def claim_attempt(
        self, challenge_id: uuid.UUID, *, profile_id: uuid.UUID, max_attempts: int, now: datetime
    ) -> VerificationChallenge | None:
        """Atomically count one attempt. None when the challenge is missing, belongs to
        another profile, is used, expired or out of attempts."""
        ...

    async def mark_used(self, challenge_id: uuid.UUID, *, now: datetime) -> bool:
        """Single use: True for the first caller only."""
        ...

    async def delete_for_profile(self, profile_id: uuid.UUID) -> int: ...


def _claimable(c: VerificationChallenge, profile_id: uuid.UUID, max_attempts: int, now: datetime) -> bool:
    return c.profile_id == profile_id and c.used_at is None and c.attempts < max_attempts and now < c.expires_at


class InMemoryVerificationChallengeStore:
    """Dict-backed challenges for tests and running without Postgres.

    Single-process only: challenges live in this process's memory (a restart
    or a second worker does not see them). Production uses
    :class:`SqlVerificationChallengeStore`.
    """

    def __init__(self) -> None:
        self.challenges: dict[uuid.UUID, VerificationChallenge] = {}
        self._lock = threading.Lock()

    async def create(self, challenge: VerificationChallenge) -> VerificationChallenge:
        with self._lock:
            if challenge.id in self.challenges:
                raise ConflictError(f"verification challenge {challenge.id} already exists")
            self.challenges[challenge.id] = challenge
        return challenge

    async def get(self, challenge_id: uuid.UUID) -> VerificationChallenge | None:
        return self.challenges.get(challenge_id)

    async def count_since(self, profile_id: uuid.UUID, since: datetime) -> int:
        return sum(1 for c in self.challenges.values() if c.profile_id == profile_id and c.created_at >= since)

    async def claim_attempt(
        self, challenge_id: uuid.UUID, *, profile_id: uuid.UUID, max_attempts: int, now: datetime
    ) -> VerificationChallenge | None:
        with self._lock:
            c = self.challenges.get(challenge_id)
            if c is None or not _claimable(c, profile_id, max_attempts, now):
                return None
            claimed = VerificationChallenge.model_validate({**c.model_dump(), "attempts": c.attempts + 1})
            self.challenges[challenge_id] = claimed
            return claimed

    async def mark_used(self, challenge_id: uuid.UUID, *, now: datetime) -> bool:
        with self._lock:
            c = self.challenges.get(challenge_id)
            if c is None or c.used_at is not None:
                return False
            self.challenges[challenge_id] = VerificationChallenge.model_validate({**c.model_dump(), "used_at": now})
            return True

    async def delete_for_profile(self, profile_id: uuid.UUID) -> int:
        with self._lock:
            ids = [cid for cid, c in self.challenges.items() if c.profile_id == profile_id]
            for cid in ids:
                del self.challenges[cid]
            return len(ids)


class SqlVerificationChallengeStore:
    """Postgres table ``voice_verification_challenges`` (migration 0004); commits per call.

    ``claim_attempt`` and ``mark_used`` are single conditional UPDATEs, so
    concurrent requests can never exceed the attempt limit or use a challenge twice.
    """

    def __init__(self, sessionmaker: Callable[[], Any] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    @staticmethod
    def _table() -> Any:
        from ddi_ai.db.tables import VoiceVerificationChallenge as Row

        return Row.__table__

    @staticmethod
    def _domain(row: Mapping[str, Any]) -> VerificationChallenge:
        return VerificationChallenge.model_validate(dict(row))

    async def create(self, challenge: VerificationChallenge) -> VerificationChallenge:
        from sqlalchemy import insert

        t = self._table()
        async with self._maker()() as session:
            result = await session.execute(insert(t).values(**challenge.model_dump()).returning(*t.c))
            row = result.mappings().one()
            await session.commit()
        return self._domain(row)

    async def get(self, challenge_id: uuid.UUID) -> VerificationChallenge | None:
        from sqlalchemy import select

        t = self._table()
        async with self._maker()() as session:
            row = (await session.execute(select(*t.c).where(t.c.id == challenge_id))).mappings().first()
        return None if row is None else self._domain(row)

    async def count_since(self, profile_id: uuid.UUID, since: datetime) -> int:
        from sqlalchemy import func, select

        t = self._table()
        stmt = select(func.count()).select_from(t).where(t.c.profile_id == profile_id, t.c.created_at >= since)
        async with self._maker()() as session:
            return int((await session.execute(stmt)).scalar_one())

    async def claim_attempt(
        self, challenge_id: uuid.UUID, *, profile_id: uuid.UUID, max_attempts: int, now: datetime
    ) -> VerificationChallenge | None:
        from sqlalchemy import update

        t = self._table()
        stmt = (
            update(t)
            .where(
                t.c.id == challenge_id,
                t.c.profile_id == profile_id,
                t.c.used_at.is_(None),
                t.c.attempts < max_attempts,
                t.c.expires_at > now,
            )
            .values(attempts=t.c.attempts + 1)
            .returning(*t.c)
        )
        async with self._maker()() as session:
            row = (await session.execute(stmt)).mappings().first()
            await session.commit()
        return None if row is None else self._domain(row)

    async def mark_used(self, challenge_id: uuid.UUID, *, now: datetime) -> bool:
        from sqlalchemy import update

        t = self._table()
        stmt = (
            update(t)
            .where(t.c.id == challenge_id, t.c.used_at.is_(None))
            .values(used_at=now)
            .returning(t.c.id)
        )
        async with self._maker()() as session:
            row = (await session.execute(stmt)).first()
            await session.commit()
        return row is not None

    async def delete_for_profile(self, profile_id: uuid.UUID) -> int:
        from sqlalchemy import delete

        t = self._table()
        async with self._maker()() as session:
            result = await session.execute(delete(t).where(t.c.profile_id == profile_id))
            await session.commit()
        return int(result.rowcount or 0)


# ------------------------------------------------------------------ revocation


def profile_audio_prefix(profile_id: uuid.UUID) -> str:
    """Storage prefix of a profile's biometric audio (enrollment samples and verification clips)."""
    return f"{PROFILE_PREFIX}/{profile_id}"


def purge_profile_audio(storage: FileStorage, profile_id: uuid.UUID) -> int:
    """Delete every stored audio file of a profile. Returns the number of files deleted."""
    deleted = 0
    for key in storage.list(profile_audio_prefix(profile_id)):
        if storage.delete(key):
            deleted += 1
    return deleted


async def revoke_voice_profile(
    profiles: VoiceProfileStore,
    challenges: VerificationChallengeStore,
    storage: FileStorage,
    profile_id: uuid.UUID,
) -> VoiceProfile:
    """Revoke a profile and purge its biometric data (Req 8.5 / 11.14).

    The store clears ``embedding`` and ``provider_voice_id``; this also deletes
    the enrollment samples and live-verification clips from file storage and the
    profile's verification challenges. Deleting the cloned voice at the provider
    is the caller's job (it needs the provider voice id *before* this call).
    """
    revoked = await profiles.revoke(profile_id)
    await challenges.delete_for_profile(profile_id)
    purge_profile_audio(storage, profile_id)
    return revoked


__all__ = [
    "CONSENT_PREFIX",
    "PROFILE_PREFIX",
    "FileConsentStore",
    "InMemoryVerificationChallengeStore",
    "InMemoryVoiceProfileStore",
    "SqlVerificationChallengeStore",
    "SqlVoiceProfileStore",
    "StoredConsent",
    "VerificationChallengeStore",
    "VoiceProfileStore",
    "consent_keys",
    "consent_prefix",
    "profile_audio_prefix",
    "purge_profile_audio",
    "revoke_voice_profile",
]
