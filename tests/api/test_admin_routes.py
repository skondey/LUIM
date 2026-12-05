"""Admin_Console API routes (paid-access task 11.7): example tests over the in-memory stack.

The app is the auth stack of ``tests/api/auth_stack.py`` plus the Admin router,
with a real :class:`~luim.admin.service.AdminService` over an
:class:`~luim.admin.service.InMemoryAdminStore` that shares the stack's
accounts and hash-chained Audit_Log. Admin access tokens come from real
Sessions (``SessionManager.create``) of accounts with MFA enabled, as the
Access_Gate requires for Admins.

Requirements: 13.1, 13.3, 13.6, 20.4, 20.5, 23.2.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from luim.admin.service import (  # noqa: E402
    ACTION_CREDIT_ADJUST,
    ACTION_EMAIL_REVEAL,
    ACTION_USER_CREATE,
    AdminService,
    CapLimitsCache,
    InMemoryAdminStore,
)
from luim.api.routers import admin as admin_routes  # noqa: E402
from luim.billing.caps import CapLimits  # noqa: E402
from luim.privacy.reauth import REAUTH_TTL_SECONDS, InMemoryReauthStore, ReauthChecker, ReauthClaim  # noqa: E402
from luim.security.audit import AuditRecord  # noqa: E402
from tests.api.auth_stack import BASE_URL, INDEX_KEY, AuthStack, build_auth_app, build_auth_stack  # noqa: E402

ADMIN_EMAIL = "root@example.com"
ADA = "ada@example.com"
REASON = "Goodwill credit after a failed run"


@dataclass
class World:
    client: TestClient
    stack: AuthStack
    admin_store: InMemoryAdminStore
    reauth: InMemoryReauthStore
    admin_id: uuid.UUID
    ada_id: uuid.UUID

    def token(self, user_id: uuid.UUID) -> tuple[dict[str, str], str]:
        """Bearer header and Session id of a fresh Session for ``user_id``."""
        pair = asyncio.run(self.stack.sessions.create(user_id))
        return {"Authorization": f"Bearer {pair.access_token}"}, str(pair.session.id)

    def reauthenticate(self, user_id: uuid.UUID, session_id: str) -> None:
        now = time.time()
        claim = ReauthClaim(session_id, str(user_id), now, now + REAUTH_TTL_SECONDS, "totp")
        asyncio.run(self.reauth.put(claim))

    def entries(self, action: str) -> list[AuditRecord]:
        return [r for r in self.stack.audit.records if r.action == action]


@pytest.fixture
def world():
    stack = build_auth_stack()
    admin_id = stack.add_account(ADMIN_EMAIL, "admin")
    stack.mfa_store.users[admin_id].enabled = True  # the Access_Gate requires MFA for Admins
    ada_id = stack.add_account(ADA, "student")
    admin_store = InMemoryAdminStore(accounts=stack.accounts, audit=stack.audit, clock=stack.clock)
    service = AdminService(
        admin_store, auth=stack.service, accounts=stack.accounts, envelope=stack.service.envelope,
        caps=CapLimitsCache(CapLimits()), index_key=INDEX_KEY, clock=stack.clock,
    )
    reauth = InMemoryReauthStore()

    def configure(app: FastAPI) -> None:
        app.include_router(admin_routes.router)
        app.state.admin_service = service
        app.state.audit_reader = stack.audit
        app.state.reauth_checker = ReauthChecker(reauth)

    with TestClient(build_auth_app(stack, configure=configure), base_url=BASE_URL) as client:
        yield World(client, stack, admin_store, reauth, admin_id, ada_id)


def test_non_admins_are_refused_and_nothing_changes(world: World) -> None:
    learner, _ = world.token(world.ada_id)
    assert world.client.get("/api/admin/users", params={"email": ADA}).status_code == 401
    assert world.client.get("/api/admin/users", params={"email": ADA}, headers=learner).status_code == 403
    body = {"user_id": str(world.ada_id), "amount": 500, "reason": REASON}
    assert world.client.post("/api/admin/credits/adjust", json=body, headers=learner).status_code == 403
    assert world.client.post("/api/admin/audit/verify", headers=learner).status_code == 403
    assert world.entries(ACTION_CREDIT_ADJUST) == []


def test_search_is_exact_and_returns_the_masked_address(world: World) -> None:
    admin, _ = world.token(world.admin_id)

    r = world.client.get("/api/admin/users", params={"email": "  Ada@Example.COM "}, headers=admin)
    assert r.status_code == 200, r.text
    assert r.json()["users"] == [{
        "id": str(world.ada_id), "masked_email": "a***@example.com", "role": "student",
        "is_active": True, "email_verified": True, "deletion_state": None,
    }]
    assert ADA not in r.text

    partial = world.client.get("/api/admin/users", params={"email": "ada@example"}, headers=admin)
    assert partial.status_code == 200 and partial.json()["users"] == []


def test_admin_can_create_regular_and_admin_users(world: World) -> None:
    admin, _ = world.token(world.admin_id)
    password = "Temporary password 123!"

    regular = world.client.post(
        "/api/admin/users",
        json={"email": "new-user@example.com", "password": password, "role": "regular", "reason": "Create the learner account"},
        headers=admin,
    )
    assert regular.status_code == 201, regular.text
    regular_view = regular.json()
    assert regular_view["role"] == "student" and regular_view["email_verified"] is False
    assert regular_view["masked_email"] == "n***@example.com"

    created_admin = world.client.post(
        "/api/admin/users",
        json={"email": "new-admin@example.com", "password": password, "role": "admin", "reason": "Create the admin account"},
        headers=admin,
    )
    assert created_admin.status_code == 201, created_admin.text
    assert created_admin.json()["role"] == "admin"
    assert [entry.outcome for entry in world.entries(ACTION_USER_CREATE)] == ["success", "success"]

    duplicate = world.client.post(
        "/api/admin/users",
        json={"email": "NEW-USER@example.com", "password": password, "role": "regular", "reason": "Create another account"},
        headers=admin,
    )
    assert duplicate.status_code == 409 and duplicate.json()["error"] == "email_exists"


def test_reveal_returns_the_address_and_is_audited_without_it(world: World) -> None:
    admin, _ = world.token(world.admin_id)

    r = world.client.post(f"/api/admin/users/{world.ada_id}/reveal-email", headers=admin)

    assert r.status_code == 200, r.text
    assert r.json() == {"id": str(world.ada_id), "email": ADA}
    [entry] = world.entries(ACTION_EMAIL_REVEAL)
    assert (entry.outcome, entry.actor_id, entry.target_id) == ("success", str(world.admin_id), str(world.ada_id))
    assert "@" not in str(entry.details)


def test_credit_adjustment_is_applied_and_audited(world: World) -> None:
    admin, _ = world.token(world.admin_id)
    body = {"user_id": str(world.ada_id), "amount": 50, "reason": REASON}

    r = world.client.post("/api/admin/credits/adjust", json=body, headers=admin)

    assert r.status_code == 200, r.text
    assert (r.json()["balance_before"], r.json()["balance"]) == (0, 50)
    [entry] = world.entries(ACTION_CREDIT_ADJUST)
    assert (entry.outcome, entry.actor_id, entry.target_id) == ("success", str(world.admin_id), str(world.ada_id))
    assert entry.details["amount"] == 50 and entry.details["reason"] == REASON


def test_invalid_fields_are_a_422_naming_each_field(world: World) -> None:
    admin, _ = world.token(world.admin_id)
    body = {"user_id": str(world.ada_id), "amount": 0, "reason": "short"}

    r = world.client.post("/api/admin/credits/adjust", json=body, headers=admin)

    assert r.status_code == 422, r.text
    assert r.json()["error"] == "validation_failed"
    assert r.json()["fields"] == [
        {"name": "amount", "rule": "amount_invalid"},
        {"name": "reason", "rule": "reason_invalid"},
    ]
    [entry] = world.entries(ACTION_CREDIT_ADJUST)
    assert entry.outcome == "failure" and entry.details["reason"] == "validation_failed"


def test_revoke_all_sessions_needs_a_fresh_reauth_then_revokes_every_session(world: World) -> None:
    admin, admin_sid = world.token(world.admin_id)
    learner, _ = world.token(world.ada_id)
    url = "/api/admin/security/revoke-all-sessions"

    refused = world.client.post(url, json={"confirm": True}, headers=admin)
    assert refused.status_code == 403 and refused.json()["error"] == "reauth_required"
    assert world.client.get("/api/admin/users", params={"email": ADA}, headers=learner).status_code == 403  # still signed in

    world.reauthenticate(world.admin_id, admin_sid)
    r = world.client.post(url, json={"confirm": True}, headers=admin)

    assert r.status_code == 200, r.text
    assert r.json()["sessions_revoked"] == 2 and r.json()["recorded"] is True
    # Tokens issued before the action are rejected on their next request, the Admin's own included.
    assert world.client.get("/api/admin/users", params={"email": ADA}, headers=admin).status_code == 401
    assert world.client.get("/api/me/sessions", headers=learner).status_code == 401
    outcomes = [(e.outcome, e.details.get("reason"), e.details.get("sessions_revoked"))
                for e in world.entries(admin_routes.ACTION_REVOKE_ALL_SESSIONS)]
    assert outcomes == [("failure", "reauth_required", None), ("success", None, 2)]


def test_audit_verify_reports_the_chain_and_the_first_broken_entry(world: World) -> None:
    admin, _ = world.token(world.admin_id)
    world.client.post(f"/api/admin/users/{world.ada_id}/reveal-email", headers=admin)
    before = len(world.stack.audit.records)

    ok = world.client.post("/api/admin/audit/verify", headers=admin)
    assert ok.status_code == 200, ok.text
    assert ok.json() == {"ok": True, "verified": before, "failed_seq": None, "reason": None}

    world.stack.audit.unsafe_replace(1, action="tampered")
    broken = world.client.post("/api/admin/audit/verify", headers=admin)
    assert broken.json() == {"ok": False, "verified": 0, "failed_seq": 1, "reason": "hash_mismatch"}
    verifications = world.entries(admin_routes.ACTION_AUDIT_VERIFY)
    assert [e.details["ok"] for e in verifications] == [True, False]

    listed = world.client.get("/api/admin/audit", params={"limit": 2}, headers=admin)
    assert listed.status_code == 200, listed.text
    assert [e["action"] for e in listed.json()["entries"]] == [admin_routes.ACTION_AUDIT_VERIFY] * 2
