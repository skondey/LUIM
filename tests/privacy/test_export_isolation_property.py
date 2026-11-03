"""Property 68: Export isolation (task 13.3).

For any multi-user dataset held in :class:`InMemoryExportDataSource` (rows in
every Req 21.1 category, Envelope-encrypted fields, Credit_Ledger entries
written by another user acting as Admin, and Audit_Log entries between users),
the archive :class:`ExportService` builds and serves to user U:

- contains every record of U in the listed categories, decrypted;
- contains no record id, content tag, user id or IP address of another user;
- contains no password hash, MFA secret, recovery-code hash, blind index,
  speaker embedding or Platform secret (the KEK).

**Validates: Requirements 21.1**
"""

# Feature: paid-access-security-and-assistant, Property 68: Export isolation

from __future__ import annotations

import asyncio
import io
import itertools
import json
import tempfile
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.accounts.mailer import FakeMailer
from ddi_ai.privacy.export import (
    ENVELOPE_CATEGORIES,
    ExportService,
    InlineExportQueue,
    InMemoryExportDataSource,
    InMemoryExportRequestStore,
)
from ddi_ai.security.audit import AuditEntry, InMemoryAuditStore
from ddi_ai.security.crypto import Envelope, aad
from ddi_ai.storage.files import LocalFileStorage

KEK = "test-kek-" + "k" * 40
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

ENVELOPE = Envelope(KEK)
for _category in ENVELOPE_CATEGORIES:
    ENVELOPE.create_data_key(_category)

# Secrets seeded for every user; none may reach any archive.
PASSWORD_MARK = "$argon2id$"
MFA_MARK = "mfasecret"
RECOVERY_MARK = "rchash"
INDEX_MARK = "hmacidx"
EMBEDDING_VALUE = 0.987654321
FORBIDDEN = (PASSWORD_MARK, MFA_MARK, RECOVERY_MARK, INDEX_MARK, str(EMBEDDING_VALUE), KEK)

KINDS = ("legal", "entitlements", "purchases", "courses", "runs", "voice", "conversations", "support", "own_audit")
ADMIN_ACTION = "admin.credit_adjust"


# ================================================================ dataset


@dataclass(frozen=True)
class UserSpec:
    index: int
    uid: uuid.UUID
    balance: int
    counts: dict[str, int]
    messages_per_conversation: int
    ledger_actors: tuple[object, ...]  # "self", "system" or another user's index (an Admin)


@dataclass(frozen=True)
class Dataset:
    users: tuple[UserSpec, ...]
    cross_audit: tuple[tuple[int, int | None], ...]  # (actor index, target index or None)


@st.composite
def datasets(draw) -> Dataset:
    n = draw(st.integers(min_value=2, max_value=4))
    uids = draw(st.lists(st.uuids(), min_size=n, max_size=n, unique=True))
    users = []
    for i, uid in enumerate(uids):
        counts = draw(st.fixed_dictionaries({k: st.integers(0, 2) for k in KINDS}))
        actors = draw(st.lists(st.one_of(st.sampled_from(["self", "system"]), st.integers(0, n - 1)), max_size=3))
        users.append(
            UserSpec(
                index=i,
                uid=uid,
                balance=draw(st.integers(0, 10_000)),
                counts=counts,
                messages_per_conversation=draw(st.integers(0, 2)),
                ledger_actors=tuple(actors),
            )
        )
    cross = draw(
        st.lists(st.tuples(st.integers(0, n - 1), st.one_of(st.none(), st.integers(0, n - 1))), max_size=6)
    )
    return Dataset(tuple(users), tuple(cross))


@dataclass
class Seeded:
    spec: UserSpec
    tag: str  # "zq<i>tag": never a substring of another user's tag, a UUID or an IP
    ip: str
    email: str
    expected: dict[str, set[Any]] = field(default_factory=dict)
    markers: set[str] = field(default_factory=set)  # strings that identify this user's data
    audit_seqs: set[int] = field(default_factory=set)  # seeded Audit_Log entries about this user


def seed_user(data: InMemoryExportDataSource, spec: UserSpec, users: tuple[UserSpec, ...], ledger_ids) -> Seeded:
    uid, tag, c = spec.uid, f"zq{spec.index}tag", spec.counts
    s = Seeded(spec=spec, tag=tag, ip=f"203.0.113.{10 + spec.index}", email=f"{tag}@example.com")
    s.markers.update({tag, str(uid), s.ip})
    exp: dict[str, set[Any]] = {
        k: set()
        for k in ("legal", "entitlements", "ledger", "purchases", "courses", "runs", "voice", "conversations",
                  "messages", "support")
    }

    def new_id(kind: str, j: int) -> uuid.UUID:
        value = uuid.uuid5(uid, f"{kind}-{j}")
        s.markers.add(str(value))
        return value

    customer = f"cus_{tag}"
    data.users[uid] = {
        "id": uid,
        "email": s.email,
        "email_ct": ENVELOPE.encrypt("email", s.email, aad("users", "email_ct", uid)),
        "display_name_ct": ENVELOPE.encrypt("profile", f"Name {tag}", aad("users", "display_name_ct", uid)),
        "stripe_customer_ct": ENVELOPE.encrypt("payment", customer, aad("users", "stripe_customer_ct", uid)),
        "password_hash": f"{PASSWORD_MARK}v=19$hash{tag}",
        "mfa_secret_ct": f"{MFA_MARK}{tag}".encode(),
        "mfa_recovery_hashes": [f"{RECOVERY_MARK}{tag}"],
        "email_hmac": f"{INDEX_MARK}{tag}",
        "security_epoch": 7,
        "role": "student",
        "mfa_enabled": True,
        "is_active": True,
        "created_at": T0 - timedelta(days=30),
    }
    exp["profile"] = {(str(uid), s.email, f"Name {tag}", customer)}
    data.preferences[uid] = {"playback_speed": "1.25"}
    data.credit_balances[uid] = spec.balance

    for j in range(c["legal"]):
        lid = new_id("legal", j)
        data.legal_acceptances.append(
            {"id": lid, "user_id": uid, "doc_type": "terms", "version": f"v{j}-{tag}", "accepted_at": T0}
        )
        exp["legal"].add(str(lid))
    for j in range(c["entitlements"]):
        eid = new_id("entitlement", j)
        data.entitlements.append(
            {"id": eid, "user_id": uid, "scope_kind": "course", "scope_ref": f"course-{tag}-{j}",
             "source": "admin_grant", "status": "active", "valid_from": T0}
        )
        exp["entitlements"].add((str(eid), f"course-{tag}-{j}"))
    for j, actor in enumerate(spec.ledger_actors):
        if actor == "system":
            actor_id, view = "system", "system"
        elif actor == "self" or actor == spec.index:
            actor_id, view = str(uid), "you"
        else:
            actor_id, view = str(users[actor].uid), "admin"  # another user acting as Admin
        entry_id = next(ledger_ids)
        data.ledger.append(
            {"id": entry_id, "user_id": uid, "kind": "adjust", "amount": 5, "actor_id": actor_id,
             "reason": f"reason {tag} {j}", "created_at": T0}
        )
        exp["ledger"].add((entry_id, f"reason {tag} {j}", view))
    for j in range(c["purchases"]):
        pid = new_id("purchase", j)
        data.purchases.append(
            {"id": pid, "user_id": uid, "plan_id": "pack-40", "plan_type": "credit_pack", "amount": "9.00",
             "currency": "EUR", "status": "paid", "credits_granted": 40, "checkout_session_id": f"cs_{tag}_{j}",
             "customer_ct": ENVELOPE.encrypt("payment", f"{customer}-{j}", aad("purchases", "customer_ct", pid)),
             "subscription_ct": None, "created_at": T0}
        )
        exp["purchases"].add((str(pid), f"{customer}-{j}"))
    for j in range(c["courses"]):
        slug = f"custom-{tag}-{j}"
        data.course_listings.append({"slug": slug, "kind": "custom", "owner_user_id": uid})
        data.courses.append({"id": new_id("course", j), "slug": slug, "title": f"Course {tag} {j}",
                             "program_name": "p", "status": "published", "course_json": {"t": tag}})
        exp["courses"].add(slug)
    for j in range(c["runs"]):
        run_id = new_id("run", j)
        data.generation_runs.append(
            {"id": run_id, "program_name": f"run-{tag}-{j}", "mode": "auto", "status": "completed"}
        )
        data.program_runs.append({"run_id": run_id, "user_id": uid, "state": "settled", "estimate_usd": "1.5"})
        exp["runs"].add((str(run_id), f"run-{tag}-{j}"))
    for j in range(c["voice"]):
        vid = new_id("voice", j)
        data.voice_profiles.append(
            {"id": vid, "owner_id": str(uid), "name": f"voice-{tag}-{j}", "provider": "xtts", "status": "active",
             "version": 1, "consent": {"scope": "own_courses"}, "embedding": [EMBEDDING_VALUE] * 4}
        )
        exp["voice"].add(str(vid))
    for j in range(c["conversations"]):
        conv_id = new_id("conversation", j)
        data.conversations.append(
            {"id": conv_id, "user_id": uid, "anon_key": None, "created_at": T0, "last_message_at": T0}
        )
        exp["conversations"].add(str(conv_id))
        for k in range(spec.messages_per_conversation):
            msg_id = new_id(f"message-{j}", k)
            content = f"question {tag} {j} {k}"
            data.messages.append(
                {"id": msg_id, "conversation_id": conv_id, "role": "user", "created_at": T0 + timedelta(seconds=k),
                 "content_ct": ENVELOPE.encrypt("assistant", content, aad("assistant_messages", "content_ct", msg_id))}
            )
            exp["messages"].add((str(conv_id), str(msg_id), content))
    for j in range(c["support"]):
        sr_id = new_id("support", j)
        message = f"help {tag} {j}"
        data.support_requests.append({
            "id": sr_id, "user_id": uid, "transcript_consent": False, "transcript_ct": None, "created_at": T0,
            "contact_email_ct": ENVELOPE.encrypt("support", s.email, aad("support_requests", "contact_email_ct", sr_id)),
            "message_ct": ENVELOPE.encrypt("support", message, aad("support_requests", "message_ct", sr_id)),
        })
        exp["support"].add((str(sr_id), s.email, message))
    s.expected = exp
    return s


async def seed_audit(audit: InMemoryAuditStore, dataset: Dataset, seeded: list[Seeded]) -> None:
    for s in seeded:
        for _ in range(s.spec.counts["own_audit"]):
            rec = await audit.append(AuditEntry(
                action="auth.sign_in", outcome="success", actor_id=str(s.spec.uid), target_id=str(s.spec.uid),
                source_ip=s.ip, details={"note": f"own {s.tag}"}, ts=T0,
            ))
            s.audit_seqs.add(rec.seq)
    for actor_i, target_i in dataset.cross_audit:
        actor = seeded[actor_i]
        target = seeded[target_i] if target_i is not None else None
        rec = await audit.append(AuditEntry(
            action=ADMIN_ACTION, outcome="success", actor_id=str(actor.spec.uid),
            target_id=str(target.spec.uid) if target is not None else None, source_ip=actor.ip,
            details={"note": f"by {actor.tag} on {target.tag if target is not None else 'none'}"}, ts=T0,
        ))
        actor.audit_seqs.add(rec.seq)
        if target is not None:
            target.audit_seqs.add(rec.seq)


# ================================================================ archive


def unzip(content: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def archive_view(files: dict[str, bytes]) -> dict[str, set[Any]]:
    def load(name: str) -> Any:
        return json.loads(files[name])

    profile = load("profile.json")["profile"]
    ledger = load("credit_ledger.json")
    courses = load("courses.json")
    convs = load("assistant_conversations.json")
    return {
        "profile": {(profile["user_id"], profile["email"], profile["display_name"], profile["payment_customer_id"])},
        "legal": {r["id"] for r in load("legal_acceptances.json")},
        "entitlements": {(r["id"], r["scope_ref"]) for r in load("entitlements.json")},
        "ledger": {(e["id"], e["reason"], e["actor_id"]) for e in ledger["entries"]},
        "purchases": {(p["id"], p["payment_customer_id"]) for p in load("purchases.json")["purchases"]},
        "courses": {c["slug"] for c in courses["courses"]},
        "runs": {(r["id"], r["program_name"]) for r in courses["runs"]},
        "voice": {v["id"] for v in load("voice_profiles.json")},
        "conversations": {c["id"] for c in convs},
        "messages": {(c["id"], m["id"], m["content"]) for c in convs for m in c["messages"]},
        "support": {(s["id"], s["contact_email"], s["message"]) for s in load("support_requests.json")},
    }


# ================================================================ property


@settings(max_examples=40, deadline=None)
@given(dataset=datasets())
def test_export_contains_exactly_the_owners_records(dataset: Dataset) -> None:
    async def scenario(root: Path) -> None:
        audit = InMemoryAuditStore(clock=lambda: T0)
        data = InMemoryExportDataSource(audit=audit)
        ledger_ids = itertools.count(1)
        seeded = [seed_user(data, spec, dataset.users, ledger_ids) for spec in dataset.users]
        await seed_audit(audit, dataset, seeded)

        queue = InlineExportQueue()
        service = ExportService(
            InMemoryExportRequestStore(),
            data,
            LocalFileStorage(root),
            ENVELOPE,
            audit=audit.append,
            mailer=FakeMailer(),
            queue=queue,
            inventory={},
            clock=lambda: T0,
        )
        queue.service = service

        for owner in seeded:
            uid = owner.spec.uid
            request = await service.request(uid)
            assert request.status == "completed"
            files = unzip((await service.download(request.id, uid)).content)
            blob = "\n".join(content.decode("utf-8") for content in files.values())

            # Every record of the owner, decrypted.
            got = archive_view(files)
            for key, want in owner.expected.items():
                assert got[key] == want, key
            assert json.loads(files["credit_ledger.json"])["balance"] == owner.spec.balance
            manifest = json.loads(files["manifest.json"])
            assert manifest["user_id"] == str(uid)
            assert manifest["unavailable_fields"] == 0

            # Audit_Log: every seeded entry about the owner, and only entries about the owner.
            shown = {e["seq"] for e in json.loads(files["audit_log.json"])}
            about_owner = {r.seq for r in audit.records if str(uid) in (r.actor_id, r.target_id)}
            assert owner.audit_seqs <= shown <= about_owner

            # Nothing that identifies another user.
            for other in seeded:
                if other is owner:
                    continue
                leaked = sorted(m for m in other.markers if m in blob)
                assert not leaked, leaked

            # No credentials, blind indexes, embeddings or Platform secrets.
            for secret in FORBIDDEN:
                assert secret not in blob, secret
            assert all("embedding" not in v for v in json.loads(files["voice_profiles.json"]))

    with tempfile.TemporaryDirectory() as root:
        asyncio.run(scenario(Path(root)))
