"""Voice recordings and embeddings encrypted at rest (task 3.10; Req 16.3, 16.9).

A real :class:`~ddi_ai.security.crypto.Envelope` (AES-256-GCM, ``voice`` data key),
local file storage in ``tmp_path`` and unattached ORM rows / a dict-backed fake
session instead of Postgres. Nothing here needs a database or network.
"""

from __future__ import annotations

import asyncio
import math
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ddi_ai.api.voice_data import install_voice_data_handler
from ddi_ai.db.tables import VoiceProfile as VoiceProfileRow
from ddi_ai.models.voice import VoiceProfile
from ddi_ai.security.audit import InMemoryAuditStore
from ddi_ai.security.crypto import Envelope
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.storage.voice_repository import VoiceRepository, _apply, _to_domain, row_embedding
from ddi_ai.voice_engine.encryption import (
    ACTION_VOICE_DATA_UNAVAILABLE,
    VoiceCipher,
    VoiceDataUnavailable,
    VoiceVault,
    cosine_similarity,
    embedding_aad,
)
from ddi_ai.voice_engine.providers.fake import wav_bytes
from tests.unit.voice_helpers import make_consent, voice_envelope

EMBEDDING = [((i * 37) % 101 - 50) / 50 for i in range(256)]  # 256-d, like voice_profiles.embedding
KEY = "voice/profiles/p1/enrollment/01-p00.wav"


@pytest.fixture
def envelope() -> Envelope:
    return voice_envelope()


@pytest.fixture
def storage(tmp_path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path)


def make_profile(**overrides) -> VoiceProfile:
    data = dict(
        id=uuid.uuid4(), owner_id="user-1", name="Jane", provider="elevenlabs",
        consent=make_consent(), embedding=EMBEDDING,
    )
    data.update(overrides)
    return VoiceProfile(**data)


def stored_row(profile: VoiceProfile, cipher: VoiceCipher) -> VoiceProfileRow:
    row = VoiceProfileRow(id=profile.id)
    _apply(row, profile, cipher)
    return row


class FakeSession:
    """Just enough of AsyncSession for VoiceRepository reads (``get``)."""

    def __init__(self, *rows: VoiceProfileRow) -> None:
        self.rows = {row.id: row for row in rows}

    async def get(self, _model, key, **_kwargs):
        return self.rows.get(key)


# --------------------------------------------------------------- embeddings


def test_embedding_round_trip_via_embedding_ct_with_plaintext_column_null(envelope):
    cipher = VoiceCipher(envelope)
    profile = make_profile()
    row = stored_row(profile, cipher)

    assert row.embedding is None  # plaintext column never written
    assert isinstance(row.embedding_ct, bytes) and len(row.embedding_ct) > 256 * 8
    assert row_embedding(row, cipher) == EMBEDDING  # exact float round trip
    assert _to_domain(row, cipher).embedding == EMBEDDING
    assert _to_domain(row, None).embedding is None  # no cipher: encrypted vector not loaded

    # The ciphertext is bound to its row id (AAD voice_profiles.embedding_ct.<id>).
    with pytest.raises(VoiceDataUnavailable) as exc:
        cipher.decrypt_embedding(uuid.uuid4(), row.embedding_ct)
    assert exc.value.reason == "decrypt_failed"
    assert envelope.decrypt("voice", row.embedding_ct, embedding_aad(profile.id))  # sanity: right AAD works


def test_embedding_write_replaces_legacy_plaintext(envelope):
    cipher = VoiceCipher(envelope)
    profile = make_profile()
    row = VoiceProfileRow(id=profile.id, embedding=list(EMBEDDING))  # legacy row
    _apply(row, profile, cipher)
    assert row.embedding is None and row.embedding_ct is not None


def test_legacy_plaintext_embedding_read_when_embedding_ct_is_null():
    row = VoiceProfileRow(id=uuid.uuid4(), embedding=list(EMBEDDING), embedding_ct=None)
    assert row_embedding(row, None) == EMBEDDING  # no key needed for not-yet-migrated rows
    assert row_embedding(row, VoiceCipher(None)) == EMBEDDING


def test_embedding_write_without_key_refused_and_row_unchanged(envelope):
    profile = make_profile()
    row = stored_row(profile, VoiceCipher(envelope))
    before = (row.name, row.embedding, bytes(row.embedding_ct))

    for missing in (VoiceCipher(None), VoiceCipher(Envelope("another-kek-0123456789abcdef0123456789"))):
        with pytest.raises(VoiceDataUnavailable) as exc:
            _apply(row, make_profile(id=profile.id, name="Renamed"), missing)
        assert exc.value.reason == "key_unavailable" and exc.value.operation == "store_embedding"
        assert (row.name, row.embedding, bytes(row.embedding_ct)) == before

    with pytest.raises(VoiceDataUnavailable):
        row_embedding(row, VoiceCipher(None))  # reading an encrypted vector without the key fails closed


def test_tampered_embedding_ciphertext_is_refused(envelope):
    cipher = VoiceCipher(envelope)
    row = stored_row(make_profile(), cipher)
    blob = bytearray(row.embedding_ct)
    blob[len(blob) // 2] ^= 0x01
    row.embedding_ct = bytes(blob)
    with pytest.raises(VoiceDataUnavailable) as exc:
        row_embedding(row, cipher)
    assert exc.value.reason == "decrypt_failed" and exc.value.code == "voice_data_unavailable"
    assert "voice data is unavailable" == str(exc.value)  # fixed message, no data


# --------------------------------------------------------------- similarity


def test_cosine_similarity_in_app():
    assert cosine_similarity(EMBEDDING, EMBEDDING) == pytest.approx(1.0)
    assert cosine_similarity(EMBEDDING, [-x for x in EMBEDDING]) == pytest.approx(-1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 2.0]) == 0.0
    assert cosine_similarity([0.0, 0.0], [1.0, 1.0]) == 0.0  # zero vector
    assert cosine_similarity([3.0, 4.0], [4.0, 3.0]) == pytest.approx(24 / 25)
    with pytest.raises(ValueError, match="length"):
        cosine_similarity([1.0], [1.0, 2.0])


def test_repository_similarity_decrypts_then_compares(envelope):
    cipher = VoiceCipher(envelope)
    profile = make_profile()
    row = stored_row(profile, cipher)
    probe = [x + (0.1 if i % 2 else -0.1) for i, x in enumerate(EMBEDDING)]
    expected = sum(a * b for a, b in zip(EMBEDDING, probe)) / (
        math.sqrt(sum(a * a for a in EMBEDDING)) * math.sqrt(sum(b * b for b in probe))
    )

    repo = VoiceRepository(FakeSession(row), cipher)  # type: ignore[arg-type]
    assert asyncio.run(repo.similarity(profile.id, probe)) == pytest.approx(expected)
    with pytest.raises(VoiceDataUnavailable):
        asyncio.run(VoiceRepository(FakeSession(row)).similarity(profile.id, probe))  # type: ignore[arg-type]

    legacy = VoiceProfileRow(id=uuid.uuid4(), embedding=list(EMBEDDING), embedding_ct=None)
    repo = VoiceRepository(FakeSession(legacy))  # type: ignore[arg-type]
    assert asyncio.run(repo.similarity(legacy.id, EMBEDDING)) == pytest.approx(1.0)


# --------------------------------------------------------------- recordings


def test_recording_written_as_enc_without_plaintext_wav(storage, envelope):
    vault = VoiceVault(storage, envelope)
    wav = wav_bytes(1.0, sample_rate=16_000)
    assert wav[:4] == b"RIFF"

    stored = vault.save(KEY, wav)
    assert stored == KEY + ".enc"
    assert storage.list("voice/profiles/p1") == [stored]  # no plaintext twin
    raw = storage.read_bytes(stored)
    assert b"RIFF" not in raw and b"WAVE" not in raw and b"fmt " not in raw
    assert wav[44:200] not in raw  # no PCM payload either
    assert vault.read(KEY) == wav and vault.read(stored) == wav
    assert vault.list("voice/profiles/p1", suffix=".wav") == [stored]


def test_legacy_plaintext_recording_is_replaced_on_write(storage, envelope):
    wav = wav_bytes(0.5, sample_rate=16_000)
    storage.save(KEY, wav)  # written before encryption existed
    vault = VoiceVault(storage, envelope)
    assert vault.read(KEY) == wav  # still readable until migrate-pii runs
    vault.save(KEY, wav)
    assert storage.list("voice/profiles/p1") == [KEY + ".enc"]


def test_recording_without_key_refused_before_any_write(storage, envelope):
    wav = wav_bytes(0.5, sample_rate=16_000)
    VoiceVault(storage, envelope).save(KEY, wav)
    before = {k: storage.read_bytes(k) for k in storage.list("voice")}

    for missing in (None, Envelope("another-kek-0123456789abcdef0123456789")):  # no KEK / no voice DEK
        vault = VoiceVault(storage, missing).bind("user-1")
        with pytest.raises(VoiceDataUnavailable) as exc:
            vault.save(KEY, b"RIFF-new-data")
        assert exc.value.reason == "key_unavailable" and exc.value.actor_id == "user-1"
        with pytest.raises(VoiceDataUnavailable):
            vault.save("voice/profiles/p2/enrollment/01.wav", wav)
        with pytest.raises(VoiceDataUnavailable):
            vault.read(KEY)
    assert {k: storage.read_bytes(k) for k in storage.list("voice")} == before


def test_tampered_or_moved_recording_is_refused(storage, envelope):
    vault = VoiceVault(storage, envelope)
    stored = vault.save(KEY, wav_bytes(0.5, sample_rate=16_000))
    raw = bytearray(storage.read_bytes(stored))

    moved = "voice/profiles/p2/enrollment/01-p00.wav.enc"
    storage.save(moved, bytes(raw))  # AAD is the logical key: a copied file does not decrypt
    with pytest.raises(VoiceDataUnavailable) as exc:
        vault.read(moved)
    assert exc.value.reason == "decrypt_failed"

    raw[-1] ^= 0x80
    storage.save(stored, bytes(raw))
    with pytest.raises(VoiceDataUnavailable) as exc:
        vault.read(KEY)
    assert exc.value.reason == "decrypt_failed" and exc.value.operation == "read_recording"
    assert exc.value.__cause__ is None and exc.value.__context__ is None  # nothing chained


# ------------------------------------------------------------------ handler


def test_handler_returns_503_and_writes_audit_entry(storage):
    app = FastAPI()
    install_voice_data_handler(app)
    audit = InMemoryAuditStore()
    app.state.voice_audit = audit.append

    @app.post("/store")
    def store() -> dict:
        VoiceVault(storage, None).bind("user-9").save(KEY, b"RIFF....WAVE")
        return {"ok": True}

    @app.get("/read")
    def read() -> dict:
        raise VoiceDataUnavailable("read_embedding", reason="decrypt_failed", target="profile-1")

    r = TestClient(app).post("/store")
    assert r.status_code == 503
    assert r.json()["error"] == "voice_data_unavailable"
    assert storage.list("voice") == []  # refused before anything was written

    r = TestClient(app).get("/read")
    assert r.status_code == 503 and r.json()["error"] == "voice_data_unavailable"

    first, second = audit.records
    assert first.action == second.action == ACTION_VOICE_DATA_UNAVAILABLE
    assert first.outcome == "failure" and first.actor_id == "user-9"
    assert first.details == {"code": "voice_data_unavailable", "operation": "store_recording", "reason": "key_unavailable"}
    assert second.target_id == "profile-1"
    assert second.details["reason"] == "decrypt_failed" and second.details["operation"] == "read_embedding"
    assert "RIFF" not in r.text


def test_handler_refusal_stands_when_audit_write_fails():
    app = FastAPI()
    install_voice_data_handler(app)
    audit = InMemoryAuditStore()
    audit.unavailable = True
    app.state.voice_audit = audit.append

    @app.get("/read")
    def read() -> dict:
        raise VoiceDataUnavailable("read_recording", reason="key_unavailable")

    r = TestClient(app).get("/read")
    assert r.status_code == 503 and r.json()["error"] == "voice_data_unavailable"
    assert audit.records == []
