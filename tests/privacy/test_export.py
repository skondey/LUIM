"""Data export (paid-access task 13.2; Req 21.1, 21.6, 21.7)."""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from ddi_ai.accounts.mailer import FakeMailer
from ddi_ai.privacy.export import (
    ACTION_EXPORT_COMPLETED,
    ACTION_EXPORT_DOWNLOADED,
    ACTION_EXPORT_NOTICE,
    ACTION_EXPORT_PURGED,
    ACTION_EXPORT_REQUESTED,
    ARCHIVE_FILES,
    DOWNLOAD_WINDOW,
    ENVELOPE_CATEGORIES,
    EXPORT_CATEGORY,
    ExportExpired,
    ExportInProgress,
    ExportNotFound,
    ExportNotReady,
    ExportService,
    InlineExportQueue,
    InMemoryExportDataSource,
    InMemoryExportRequestStore,
    export_aad,
    export_file_key,
)
from ddi_ai.security.anomaly import DATA_EXPORTS_PLATFORM, PLATFORM_SUBJECT, AnomalyDetector, InMemoryAnomalyStore
from ddi_ai.security.audit import InMemoryAuditStore
from ddi_ai.security.crypto import DecryptionError, Envelope, aad
from ddi_ai.storage.files import LocalFileStorage

KEK = "test-kek-" + "k" * 40
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def make_envelope() -> Envelope:
    envelope = Envelope(KEK)
    for category in ENVELOPE_CATEGORIES:
        envelope.create_data_key(category)
    return envelope


def seed_user(data: InMemoryExportDataSource, env: Envelope, *, email: str, name: str, secret: str) -> uuid.UUID:
    """One user with a row in every exported table; ``secret`` tags their content."""
    uid = uuid.uuid4()
    data.users[uid] = {
        "id": uid,
        "email": email,
        "email_ct": env.encrypt("email", email, aad("users", "email_ct", uid)),
        "display_name_ct": env.encrypt("profile", name, aad("users", "display_name_ct", uid)),
        "password_hash": f"$argon2id$hash-{secret}",
        "mfa_secret_ct": b"mfa-" + secret.encode(),
        "email_hmac": "h" * 64,
        "role": "student",
        "mfa_enabled": True,
        "is_active": True,
        "created_at": T0 - timedelta(days=30),
    }
    data.preferences[uid] = {"playback_speed": Decimal("1.25")}
    data.legal_acceptances.append({"id": uuid.uuid4(), "user_id": uid, "doc_type": "terms", "version": "v1", "accepted_at": T0})
    data.entitlements.append(
        {"id": uuid.uuid4(), "user_id": uid, "scope_kind": "course", "scope_ref": f"course-{secret}",
         "source": "admin_grant", "status": "active", "valid_from": T0}
    )
    data.credit_balances[uid] = 40
    data.ledger.append({"id": 1, "user_id": uid, "kind": "grant", "amount": 40, "actor_id": "system", "created_at": T0})
    purchase_id = uuid.uuid4()
    data.purchases.append(
        {"id": purchase_id, "user_id": uid, "plan_id": "pack-40", "plan_type": "credit_pack", "amount": Decimal("9.00"),
         "currency": "EUR", "status": "paid", "credits_granted": 40,
         "customer_ct": env.encrypt("payment", f"cus_{secret}", aad("purchases", "customer_ct", purchase_id)),
         "subscription_ct": None, "created_at": T0}
    )
    slug = f"custom-{secret}"
    data.course_listings.append({"slug": slug, "kind": "custom", "owner_user_id": uid})
    data.courses.append({"id": uuid.uuid4(), "slug": slug, "title": f"Course {secret}", "program_name": "p",
                         "status": "published", "course_json": {"t": secret}})
    run_id = uuid.uuid4()
    data.generation_runs.append({"id": run_id, "program_name": f"run-{secret}", "mode": "auto", "status": "completed"})
    data.program_runs.append({"run_id": run_id, "user_id": uid, "state": "settled", "estimate_usd": Decimal("1.5")})
    data.voice_profiles.append({"id": uuid.uuid4(), "owner_id": str(uid), "name": f"voice-{secret}",
                                "provider": "xtts", "status": "active", "version": 1,
                                "consent": {"scope": "own_courses"}, "embedding": [0.1] * 4})
    conv_id, msg_id = uuid.uuid4(), uuid.uuid4()
    data.conversations.append({"id": conv_id, "user_id": uid, "anon_key": None, "created_at": T0, "last_message_at": T0})
    data.messages.append({"id": msg_id, "conversation_id": conv_id, "role": "user", "created_at": T0,
                          "content_ct": env.encrypt("assistant", f"question {secret}",
                                                    aad("assistant_messages", "content_ct", msg_id))})
    sr_id = uuid.uuid4()
    data.support_requests.append({
        "id": sr_id, "user_id": uid, "transcript_consent": False, "transcript_ct": None, "created_at": T0,
        "contact_email_ct": env.encrypt("support", email, aad("support_requests", "contact_email_ct", sr_id)),
        "message_ct": env.encrypt("support", f"help {secret}", aad("support_requests", "message_ct", sr_id)),
    })
    return uid


@pytest.fixture
def world(tmp_path):
    env = make_envelope()
    audit = InMemoryAuditStore()
    data = InMemoryExportDataSource(audit=audit)
    alice = seed_user(data, env, email="alice@example.com", name="Alice Liddell", secret="alicesecret")
    bob = seed_user(data, env, email="bob@example.org", name="Bob Builder", secret="bobsecret")
    clock = Clock(T0)
    mailer = FakeMailer()
    detector_store = InMemoryAnomalyStore()
    queue = InlineExportQueue()
    service = ExportService(
        InMemoryExportRequestStore(),
        data,
        LocalFileStorage(tmp_path),
        env,
        audit=audit.append,
        mailer=mailer,
        queue=queue,
        detector=AnomalyDetector(detector_store, clock=clock),
        inventory={},
        app_name="DDI-Ai",
        base_url="https://ddi.example.test",
        clock=clock,
    )
    queue.service = service
    return {"service": service, "env": env, "audit": audit, "data": data, "alice": alice, "bob": bob,
            "clock": clock, "mailer": mailer, "detector_store": detector_store, "root": tmp_path}


def unzip(content: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


async def test_archive_contains_only_the_owners_data(world):
    service, alice, bob = world["service"], world["alice"], world["bob"]
    request = await service.request(alice)
    assert request.status == "completed"

    files = unzip((await service.download(request.id, alice)).content)
    assert set(ARCHIVE_FILES) | {"manifest.json", "categories.json"} <= set(files)
    blob = b"\n".join(files.values()).decode("utf-8")

    profile = json.loads(files["profile.json"])["profile"]
    assert profile["email"] == "alice@example.com"
    assert profile["display_name"] == "Alice Liddell"
    conversations = json.loads(files["assistant_conversations.json"])
    assert conversations[0]["messages"][0]["content"] == "question alicesecret"
    support = json.loads(files["support_requests.json"])
    assert support[0]["message"] == "help alicesecret"
    purchases = json.loads(files["purchases.json"])["purchases"]
    assert purchases[0]["payment_customer_id"] == "cus_alicesecret"
    assert json.loads(files["courses.json"])["courses"][0]["slug"] == "custom-alicesecret"
    assert json.loads(files["credit_ledger.json"])["balance"] == 40

    # Nothing of Bob, and no secrets of Alice.
    for forbidden in ("bob@example.org", "Bob Builder", "bobsecret", str(bob), "$argon2id$", "mfa-alicesecret", "h" * 64):
        assert forbidden not in blob
    assert "embedding" not in json.loads(files["voice_profiles.json"])[0]
    assert json.loads(files["manifest.json"])["unavailable_fields"] == 0


async def test_archive_is_encrypted_at_rest(world):
    service, env, alice = world["service"], world["env"], world["alice"]
    request = await service.request(alice)
    key = export_file_key(request.id)
    assert request.file_key == key == f"private/exports/{request.id}.zip.enc"

    stored = (world["root"] / key).read_bytes()
    assert not stored.startswith(b"PK")
    assert b"alice@example.com" not in stored and b"alicesecret" not in stored
    assert unzip(env.decrypt(EXPORT_CATEGORY, stored, export_aad(key)))  # a valid ZIP after decryption
    with pytest.raises(DecryptionError):
        env.decrypt(EXPORT_CATEGORY, stored, export_aad(export_file_key(uuid.uuid4())))


async def test_new_export_refused_while_one_is_pending_or_in_progress(world):
    service, alice, bob = world["service"], world["alice"], world["bob"]
    service.queue = None  # nothing runs: the request stays pending
    pending = await service.request(alice)
    assert pending.status == "pending"
    with pytest.raises(ExportInProgress):
        await service.request(alice)
    assert (await service.request(bob)).status == "pending"  # other users are not affected

    assert (await service.requests.claim(pending.id)).status == "in_progress"
    with pytest.raises(ExportInProgress):
        await service.request(alice)
    with pytest.raises(ExportNotReady):
        await service.download(pending.id, alice)

    # Back to pending so the worker can claim it (the manual claim above stood in for a running worker).
    service.requests.rows[pending.id] = replace(service.requests.rows[pending.id], status="pending")
    assert await service.run(pending.id) == "completed"
    assert await service.run(pending.id) == "skipped:completed"  # duplicate delivery does nothing
    assert (await service.request(alice)).status == "pending"  # allowed again once finished


async def test_download_is_owner_only_and_ends_after_seven_days(world):
    service, clock, alice, bob = world["service"], world["clock"], world["alice"], world["bob"]
    request = await service.request(alice)

    with pytest.raises(ExportNotFound):
        await service.download(request.id, bob)
    with pytest.raises(ExportNotFound):
        await service.download(uuid.uuid4(), alice)

    clock.now = T0 + DOWNLOAD_WINDOW - timedelta(seconds=1)
    assert (await service.download(request.id, alice)).content
    clock.now = T0 + DOWNLOAD_WINDOW
    with pytest.raises(ExportExpired):
        await service.download(request.id, alice)
    assert (await service.status(alice))[0]["downloadable"] is False

    assert await service.purge_expired() == 1
    assert not (world["root"] / export_file_key(request.id)).exists()
    assert (await service.requests.get(request.id)).file_key is None


async def test_notice_contains_no_pii(world):
    service, mailer, alice = world["service"], world["mailer"], world["alice"]
    request = await service.request(alice)

    [message] = mailer.outbox
    assert message.to == "alice@example.com"
    text = f"{message.subject}\n{message.body}"
    for pii in ("alice@example.com", "Alice", "alicesecret", str(alice), str(request.id), "cus_"):
        assert pii not in text
    assert "@" not in text
    assert "https://ddi.example.test/settings/privacy" in message.body
    assert "7 days" in message.body


async def test_steps_are_audited_and_export_counted(world):
    service, audit, alice, bob = world["service"], world["audit"], world["alice"], world["bob"]
    request = await service.request(alice)
    service.queue = None
    await service.request(bob)  # stays pending
    with pytest.raises(ExportInProgress):
        await service.request(bob)
    with pytest.raises(ExportNotFound):
        await service.download(request.id, bob)
    await service.download(request.id, alice)

    records = audit.records
    by_action = {(r.action, r.outcome) for r in records}
    for expected in (
        (ACTION_EXPORT_REQUESTED, "success"),
        (ACTION_EXPORT_REQUESTED, "failure"),
        (ACTION_EXPORT_COMPLETED, "success"),
        (ACTION_EXPORT_NOTICE, "success"),
        (ACTION_EXPORT_DOWNLOADED, "success"),
        (ACTION_EXPORT_DOWNLOADED, "failure"),
    ):
        assert expected in by_action
    completed = next(r for r in records if r.action == ACTION_EXPORT_COMPLETED)
    assert completed.target_id == str(alice) and completed.details["request_id"] == str(request.id)
    refused = next(r for r in records if r.action == ACTION_EXPORT_DOWNLOADED and r.outcome == "failure")
    assert refused.actor_id == str(bob) and refused.details == {"reason": "not_owner"}
    assert (await audit.verify()).ok

    clock = world["clock"]
    clock.now = T0 + DOWNLOAD_WINDOW
    await service.purge_expired()
    assert any(r.action == ACTION_EXPORT_PURGED for r in audit.records)

    counted = world["detector_store"].count(DATA_EXPORTS_PLATFORM, PLATFORM_SUBJECT, T0.timestamp(), 3600.0)
    assert counted == 2  # alice's and bob's accepted requests


async def test_audit_entries_by_others_are_scrubbed(world):
    service, audit, alice, bob = world["service"], world["audit"], world["alice"], world["bob"]
    from ddi_ai.security.audit import AuditEntry

    await audit.append(AuditEntry(action="admin.credit_adjust", outcome="success", actor_id=str(bob),
                                  target_id=str(alice), source_ip="203.0.113.7", details={"note": "bobsecret"}, ts=T0))
    await audit.append(AuditEntry(action="auth.sign_in", outcome="success", actor_id=str(alice),
                                  target_id=str(alice), source_ip="198.51.100.4", ts=T0))
    request = await service.request(alice)
    files = unzip((await service.download(request.id, alice)).content)
    entries = json.loads(files["audit_log.json"])
    by_admin = next(e for e in entries if e["action"] == "admin.credit_adjust")
    assert by_admin["actor"] == "other" and "source_ip" not in by_admin and "details" not in by_admin
    own = next(e for e in entries if e["action"] == "auth.sign_in")
    assert own["actor"] == "you" and own["source_ip"] == "198.51.100.4"
    blob = files["audit_log.json"].decode()
    assert str(bob) not in blob and "203.0.113.7" not in blob and "bobsecret" not in blob
