"""``ddi security migrate-pii`` (task 3.9, Req 16.2, 16.3).

In-memory fakes for the database side (:class:`FakePiiStore`, :class:`FakeKeyStore`);
real :class:`Envelope` and :class:`LocalFileStorage` under ``tmp_path``.
"""

from __future__ import annotations

import copy
import os
import uuid
from collections.abc import Sequence
from typing import Any

import pytest

from ddi_ai.security.crypto import Envelope, aad, blind_index
from ddi_ai.security.migrate_pii import (
    COL_DISPLAY_NAME,
    COL_EMAIL,
    COL_EMBEDDING,
    REQUIRED_COLUMNS,
    CipherUpdate,
    EmailUpdate,
    EmbeddingRow,
    PlainRow,
    ensure_data_keys,
    format_report,
    migrate_pii,
)
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.voice_engine.encryption import VoiceCipher, VoiceVault

KEK = "k" * 40
INDEX_KEY = "i" * 40
CATEGORIES = ("email", "profile", "voice")


# ------------------------------------------------------------------ fakes


class FakePiiStore:
    """``users`` / ``voice_profiles`` in dicts; each ``save_*`` is an all-or-nothing commit."""

    def __init__(self, *, display_name_column: bool = False) -> None:
        self.display_name_column = display_name_column
        self.users: dict[uuid.UUID, dict[str, Any]] = {}
        self.profiles: dict[uuid.UUID, dict[str, Any]] = {}
        self.fail_on_save: int | None = None  # 1-based save call that raises before committing
        self.save_calls = 0

    def add_user(self, email: str, display_name: str | None = None) -> uuid.UUID:
        uid = uuid.uuid4()
        self.users[uid] = {
            "email": email, "email_ct": None, "email_hmac": None,
            "display_name": display_name, "display_name_ct": None,
        }
        return uid

    def add_profile(self, embedding: Sequence[float] | None) -> uuid.UUID:
        pid = uuid.uuid4()
        self.profiles[pid] = {"embedding": list(embedding) if embedding else None, "embedding_ct": None}
        return pid

    async def present_columns(self) -> frozenset[str]:
        cols = {*REQUIRED_COLUMNS, COL_EMAIL, COL_EMBEDDING}
        if self.display_name_column:
            cols.add(COL_DISPLAY_NAME)
        return frozenset(cols)

    @staticmethod
    def _is_pending(step: str, row: dict[str, Any]) -> bool:
        if step == "emails":
            return row["email"] is not None and (row["email_ct"] is None or row["email_hmac"] is None)
        if step == "display_names":
            return row["display_name"] is not None and row["display_name_ct"] is None
        return row["embedding"] is not None and row["embedding_ct"] is None

    def _pending(self, step: str, after: uuid.UUID | None = None) -> list[uuid.UUID]:
        table = self.profiles if step == "embeddings" else self.users
        return sorted(i for i, r in table.items() if self._is_pending(step, r) and (after is None or i > after))

    async def count_pending(self, step: str) -> int:
        return len(self._pending(step))

    async def fetch_emails(self, after: uuid.UUID | None, limit: int) -> list[PlainRow]:
        return [PlainRow(i, self.users[i]["email"]) for i in self._pending("emails", after)[:limit]]

    async def fetch_display_names(self, after: uuid.UUID | None, limit: int) -> list[PlainRow]:
        return [PlainRow(i, self.users[i]["display_name"]) for i in self._pending("display_names", after)[:limit]]

    async def fetch_embeddings(self, after: uuid.UUID | None, limit: int) -> list[EmbeddingRow]:
        ids = self._pending("embeddings", after)[:limit]
        return [EmbeddingRow(i, tuple(self.profiles[i]["embedding"])) for i in ids]

    def _begin(self) -> None:
        self.save_calls += 1
        if self.fail_on_save == self.save_calls:
            raise RuntimeError("simulated database failure")

    async def save_emails(self, updates: Sequence[EmailUpdate]) -> tuple[int, int]:
        self._begin()
        staged = copy.deepcopy(self.users)
        updated = conflicts = 0
        for item in updates:
            row = staged[item.id]
            if not self._is_pending("emails", row):
                continue
            if any(o["email_hmac"] == item.email_hmac for oid, o in staged.items() if oid != item.id):
                conflicts += 1  # unique users.email_hmac
                continue
            row.update(email_ct=item.email_ct, email_hmac=item.email_hmac)
            updated += 1
        self.users = staged
        return updated, conflicts

    async def save_display_names(self, updates: Sequence[CipherUpdate]) -> int:
        self._begin()
        staged = copy.deepcopy(self.users)
        updated = 0
        for item in updates:
            if self._is_pending("display_names", staged[item.id]):
                staged[item.id]["display_name_ct"] = item.ciphertext
                updated += 1
        self.users = staged
        return updated

    async def save_embeddings(self, updates: Sequence[CipherUpdate]) -> int:
        self._begin()
        staged = copy.deepcopy(self.profiles)
        updated = 0
        for item in updates:
            if self._is_pending("embeddings", staged[item.id]):
                staged[item.id].update(embedding_ct=item.ciphertext, embedding=None)
                updated += 1
        self.profiles = staged
        return updated


class FakeKeyStore:
    def __init__(self) -> None:
        self.rows: dict[str, tuple[bytes, int]] = {}

    async def load_wrapped(self, categories: Sequence[str]) -> dict[str, bytes]:
        return {c: w for c, (w, _) in self.rows.items() if c in categories}

    async def insert_if_absent(self, category: str, wrapped: bytes, kek_version: int) -> None:
        self.rows.setdefault(category, (wrapped, kek_version))


# ------------------------------------------------------------------ helpers


def _envelope() -> Envelope:
    env = Envelope(KEK)
    for category in CATEGORIES:
        env.create_data_key(category)
    return env


def _voice_files(tmp_path: Any, env: Envelope) -> tuple[LocalFileStorage, dict[str, bytes]]:
    """Two plaintext recordings, one already encrypted recording and a JSON metadata file."""
    storage = LocalFileStorage(tmp_path / "storage")
    plain = {
        f"voice/profiles/{uuid.uuid4()}/enrollment/01-p00.wav": b"RIFF" + os.urandom(64),
        "voice/uploads/up1/clips/c1.wav": b"RIFF" + os.urandom(64),
    }
    for key, data in plain.items():
        storage.save(key, data)
    VoiceVault(storage, env).save(f"voice/profiles/{uuid.uuid4()}/enrollment/01-p00.wav", b"RIFF-already")
    storage.save("voice/uploads/up1/upload.json", b'{"clips": []}')
    return storage, plain


def _snapshot(store: FakePiiStore, storage: LocalFileStorage) -> Any:
    files = {k: storage.read_bytes(k) for k in storage.list("")}
    return copy.deepcopy(store.users), copy.deepcopy(store.profiles), files


async def _run(store: FakePiiStore, storage: LocalFileStorage | None, env: Envelope | None, **kw: Any) -> Any:
    return await migrate_pii(store=store, storage=storage, envelope=env, index_key=INDEX_KEY, **kw)


# ------------------------------------------------------------------ tests


async def test_fills_ciphertext_and_encrypts_voice_files(tmp_path: Any) -> None:
    env = _envelope()
    store = FakePiiStore(display_name_column=True)
    alice = store.add_user("  Alice@Example.COM ", display_name=" Alice A ")
    for email in ("bob@example.com", "carol@example.com"):
        store.add_user(email)
    vector = [0.25, -1.5, 3.0]
    profile = store.add_profile(vector)
    storage, plain = _voice_files(tmp_path, env)

    report = await _run(store, storage, env, batch_size=2)

    row = store.users[alice]  # normalised exactly like sign-up
    assert env.decrypt_text("email", row["email_ct"], aad("users", "email_ct", alice)) == "alice@example.com"
    assert row["email_hmac"] == blind_index("alice@example.com", INDEX_KEY)
    assert env.decrypt_text("profile", row["display_name_ct"], aad("users", "display_name_ct", alice)) == "Alice A"
    assert all(u["email_ct"] is not None and u["email_hmac"] is not None for u in store.users.values())

    assert store.profiles[profile]["embedding"] is None
    assert VoiceCipher(env).decrypt_embedding(profile, store.profiles[profile]["embedding_ct"]) == vector

    vault = VoiceVault(storage, env)
    for key, data in plain.items():
        assert not storage.exists(key)  # plaintext removed
        assert data not in storage.read_bytes(key + ".enc")
        assert vault.read(key) == data
    assert storage.exists("voice/uploads/up1/upload.json")  # not a recording

    assert (report.emails.migrated, report.emails.remaining) == (3, 0)
    assert (report.display_names.migrated, report.embeddings.migrated) == (1, 1)
    assert (report.voice_files.encrypted, report.voice_files.already_encrypted) == (2, 1)
    assert report.complete


async def test_second_run_changes_nothing(tmp_path: Any) -> None:
    env = _envelope()
    store = FakePiiStore()
    for i in range(3):
        store.add_user(f"user{i}@example.com")
    store.add_profile([1.0, 2.0])
    storage, _ = _voice_files(tmp_path, env)
    await _run(store, storage, env)
    before = _snapshot(store, storage)
    saves = store.save_calls

    report = await _run(store, storage, env)

    assert _snapshot(store, storage) == before
    assert store.save_calls == saves  # nothing pending, nothing written
    assert (report.emails.pending, report.emails.migrated, report.embeddings.migrated) == (0, 0, 0)
    assert (report.voice_files.pending, report.voice_files.already_encrypted) == (0, 3)
    assert report.complete


async def test_resumes_after_mid_run_failure(tmp_path: Any) -> None:
    env = _envelope()
    store = FakePiiStore()
    for i in range(5):
        store.add_user(f"user{i}@example.com")
    store.fail_on_save = 2  # first batch commits, the second one fails

    with pytest.raises(RuntimeError):
        await _run(store, None, env, batch_size=2)
    done = {i: r["email_ct"] for i, r in store.users.items() if r["email_ct"] is not None}
    assert len(done) == 2

    store.fail_on_save = None
    report = await _run(store, None, env, batch_size=2)

    assert (report.emails.pending, report.emails.migrated, report.emails.remaining) == (3, 3, 0)
    assert all(store.users[i]["email_ct"] == ct for i, ct in done.items())  # committed rows not redone
    assert all(r["email_ct"] is not None for r in store.users.values())


async def test_interrupted_voice_file_is_finished_or_flagged(tmp_path: Any) -> None:
    env = _envelope()
    cipher = VoiceCipher(env)
    storage = LocalFileStorage(tmp_path / "storage")
    ok, bad = "voice/profiles/p1/enrollment/01.wav", "voice/profiles/p2/enrollment/01.wav"
    storage.save(ok, b"RIFF-ok")
    storage.save(ok + ".enc", cipher.encrypt_recording(ok, b"RIFF-ok"))  # crash before the plaintext delete
    storage.save(bad, b"RIFF-plain")
    storage.save(bad + ".enc", cipher.encrypt_recording(bad, b"RIFF-other"))

    report = await _run(FakePiiStore(), storage, env)

    assert not storage.exists(ok)
    assert storage.exists(bad) and storage.exists(bad + ".enc")  # mismatch: both kept
    assert (report.voice_files.encrypted, report.voice_files.needs_review) == (1, 1)
    assert not report.complete


async def test_duplicate_normalised_email_is_a_conflict() -> None:
    store = FakePiiStore()
    store.add_user("dup@example.com")
    store.add_user(" DUP@example.com")

    report = await _run(store, None, _envelope())

    assert (report.emails.migrated, report.emails.conflicts, report.emails.remaining) == (1, 1, 1)
    assert sum(r["email_ct"] is None for r in store.users.values()) == 1


async def test_dry_run_only_counts(tmp_path: Any) -> None:
    env = _envelope()
    store = FakePiiStore()
    store.add_user("a@example.com")
    store.add_profile([1.0])
    storage, _ = _voice_files(tmp_path, env)
    before = _snapshot(store, storage)

    report = await _run(store, storage, None, dry_run=True)

    assert _snapshot(store, storage) == before
    assert (report.emails.pending, report.embeddings.pending, report.voice_files.pending) == (1, 1, 2)


async def test_output_has_counts_but_no_pii(tmp_path: Any) -> None:
    env = _envelope()
    store = FakePiiStore()
    emails = ["alice.secret@example.com", "bob.hidden@example.org", "carol@example.net"]
    ids = [store.add_user(e) for e in emails]
    storage, plain = _voice_files(tmp_path, env)

    for dry_run in (True, False):
        report = await _run(store, storage, None if dry_run else env, dry_run=dry_run)
        text = "\n".join(format_report(report))
        assert "pending 3" in text
        if not dry_run:
            assert "emails: pending 3, migrated 3" in text
            assert "encrypted 2" in text
        lowered = text.lower()
        for email in emails:
            assert email not in lowered and email.split("@")[0] not in lowered
        assert "example." not in lowered
        assert all(str(i) not in text for i in ids)
        assert "voice/" not in text and all(k not in text for k in plain)


async def test_ensure_data_keys_creates_missing_keys_once() -> None:
    keys = FakeKeyStore()

    env, created = await ensure_data_keys(KEK, keys, ["email", "voice"])
    assert created == ["email", "voice"] and set(keys.rows) == {"email", "voice"}
    blob = env.encrypt("email", "a@example.com", aad("users", "email_ct", 1))

    again, created_again = await ensure_data_keys(KEK, keys, ["email", "voice"])
    assert created_again == []
    assert again.decrypt_text("email", blob, aad("users", "email_ct", 1)) == "a@example.com"
