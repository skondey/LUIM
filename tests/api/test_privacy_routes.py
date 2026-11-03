"""Privacy and legal routes (paid-access task 13.7; Req 5.4, 21.1, 21.2, 21.6, 21.9, 22.5-22.10).

The app is the auth stack from ``tests/api/auth_stack.py`` (real Access_Gate,
SessionManager and hash-chained audit store) plus the privacy and legal routers,
a real ExportService (in-memory request store, LocalFileStorage, real Envelope),
a real DeletionService over the stack's account store and the stack's
``security_event``, and a LegalService that is also the Gate's ``terms`` source.
Re-authentication claims are put into an InMemoryReauthStore directly (the
``/reauth`` route itself is covered by ``tests/privacy/test_reauth.py``).
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from fastapi import Depends, FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.access.gate import require  # noqa: E402
from ddi_ai.access.model import Policy  # noqa: E402
from ddi_ai.access.registry import check_route_policies  # noqa: E402
from ddi_ai.api.routers import ROUTERS  # noqa: E402
from ddi_ai.api.routers import legal as legal_routes  # noqa: E402
from ddi_ai.api.routers import privacy as privacy_routes  # noqa: E402
from ddi_ai.config.schema import LegalDocument  # noqa: E402
from ddi_ai.privacy.deletion import (  # noqa: E402
    ACTION_DELETION_REQUESTED,
    DeletionService,
    InMemoryAccountData,
    InMemoryDeletionStore,
)
from ddi_ai.privacy.export import (  # noqa: E402
    ACTION_EXPORT_REQUESTED,
    ENVELOPE_CATEGORIES,
    ExportService,
    InMemoryExportDataSource,
    InMemoryExportRequestStore,
)
from ddi_ai.privacy.legal import (  # noqa: E402
    ACTION_COOKIE_CONSENT,
    ACTION_LEGAL_ACCEPTED,
    InMemoryLegalAcceptanceStore,
    LegalService,
)
from ddi_ai.privacy.reauth import REAUTH_TTL_SECONDS, InMemoryReauthStore, ReauthChecker, ReauthClaim  # noqa: E402
from ddi_ai.security.audit import ANONYMOUS_ACTOR  # noqa: E402
from ddi_ai.security.crypto import Envelope  # noqa: E402
from ddi_ai.security.egress import PII_CATEGORIES  # noqa: E402
from ddi_ai.storage.files import LocalFileStorage  # noqa: E402
from tests.api.auth_stack import KEK, LEGAL, AuthStack, build_auth_app, build_auth_stack  # noqa: E402

BASE_URL = "https://testserver"
EMAIL = "ada@example.com"


@dataclass
class World:
    client: TestClient
    app: FastAPI
    stack: AuthStack
    reauth: InMemoryReauthStore
    exports: InMemoryExportRequestStore
    deletions: InMemoryDeletionStore
    legal: LegalService
    user_id: uuid.UUID

    def session(self) -> tuple[dict[str, str], str]:
        pair = asyncio.run(self.stack.sessions.create(self.user_id))
        return {"Authorization": f"Bearer {pair.access_token}"}, str(pair.session.id)

    def reauthenticate(self, session_id: str) -> None:
        now = time.time()
        asyncio.run(self.reauth.put(ReauthClaim(session_id, str(self.user_id), now, now + REAUTH_TTL_SECONDS)))

    def entries(self, action: str) -> list:
        return [r for r in self.stack.audit.records if r.action == action]


def legal_documents(tmp_path: Path) -> list[LegalDocument]:
    out = []
    for doc_type, version, effective, reaccept in (
        ("terms", LEGAL.terms, date(2026, 1, 1), False),
        ("terms", "2026-03", date(2026, 3, 1), True),  # in effect at the stack clock (2026-03-02)
        ("privacy", LEGAL.privacy, date(2026, 1, 1), False),
        ("cookies", "1", date(2026, 1, 1), False),
    ):
        path = tmp_path / f"{doc_type}-{version}.md"
        path.write_text(f"# {doc_type}\n\nVersion {version} text.\n", encoding="utf-8")
        out.append(
            LegalDocument(
                type=doc_type, version=version, effective_date=effective, path=str(path),
                requires_reacceptance=reaccept,
            )
        )
    return out


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    stack = build_auth_stack()
    user_id = stack.add_account(EMAIL, "student")
    stack.accounts.legal.extend([(user_id, "terms", LEGAL.terms, stack.clock()),
                                 (user_id, "privacy", LEGAL.privacy, stack.clock())])

    envelope = Envelope(KEK)
    for category in ENVELOPE_CATEGORIES:
        envelope.create_data_key(category)
    exports = InMemoryExportRequestStore()
    export_service = ExportService(
        exports, InMemoryExportDataSource(audit=stack.audit), LocalFileStorage(tmp_path / "storage"), envelope,
        audit=stack.audit.append, clock=stack.clock,
    )
    deletions = InMemoryDeletionStore(accounts=stack.accounts, audit=stack.audit.append)
    deletion_service = DeletionService(
        deletions, InMemoryAccountData(accounts=stack.accounts), security_event=stack.service.security_event,
        clock=stack.clock,
    )
    legal = LegalService(
        legal_documents(tmp_path),
        InMemoryLegalAcceptanceStore(accounts=stack.accounts, audit=stack.audit.append),
        clock=stack.clock,
    )
    stack.gate.terms = legal  # Subject.needs_terms
    reauth = InMemoryReauthStore()

    def configure(app: FastAPI) -> None:
        app.include_router(privacy_routes.router)
        app.include_router(legal_routes.router)

        @app.get("/probe")
        async def probe(subject=Depends(require(Policy()))) -> dict[str, str]:  # noqa: B008 - FastAPI idiom
            return {"user_id": str(subject.user_id)}

        app.state.reauth_checker = ReauthChecker(reauth)
        app.state.export_service = export_service
        app.state.deletion_service = deletion_service
        app.state.legal_service = legal

    app = build_auth_app(stack, configure=configure)
    with TestClient(app, base_url=BASE_URL) as client:
        yield World(client, app, stack, reauth, exports, deletions, legal, user_id)


def accept_current(world: World, headers: dict[str, str]) -> None:
    r = world.client.post("/api/legal/accept", json={"documents": [{"type": "terms", "version": "2026-03"}]},
                          headers=headers)
    assert r.status_code == 200, r.text


def test_routes_are_registered_with_exactly_one_policy_each() -> None:
    assert legal_routes.router in ROUTERS and privacy_routes.router in ROUTERS
    assert check_route_policies(legal_routes.router) == []
    assert check_route_policies(privacy_routes.router) == []
    paths = {route.path for route in privacy_routes.router.routes}  # type: ignore[attr-defined]
    assert "/api/privacy/reauth" in paths  # task 13.1 route kept


def test_legal_documents_are_public_with_version_and_effective_date(world: World) -> None:
    listing = world.client.get("/api/legal")
    assert listing.status_code == 200
    assert [(d["type"], d["version"], d["effective_date"]) for d in listing.json()["documents"]] == [
        ("terms", "2026-03", "2026-03-01"), ("privacy", LEGAL.privacy, "2026-01-01"), ("cookies", "1", "2026-01-01"),
    ]

    terms = world.client.get("/api/legal/terms")
    assert terms.status_code == 200
    assert terms.json()["version"] == "2026-03" and "Version 2026-03 text." in terms.json()["content"]
    assert world.client.get("/api/legal/eula").status_code == 404


def test_reacceptance_blocks_access_until_the_new_version_is_accepted(world: World) -> None:
    headers, _ = world.session()

    blocked = world.client.get("/probe", headers=headers)
    assert blocked.status_code == 403 and blocked.json()["error"] == "terms_acceptance_required"
    pending = world.client.get("/api/legal/pending", headers=headers).json()
    assert pending["needs_terms"] and [(d["type"], d["version"]) for d in pending["pending"]] == [("terms", "2026-03")]

    stale = world.client.post("/api/legal/accept", json={"documents": [{"type": "terms", "version": LEGAL.terms}]},
                              headers=headers)
    assert stale.status_code == 409 and stale.json()["error"] == "legal_version_not_current"
    assert world.client.post("/api/legal/accept", json={"documents": []}, headers=headers).status_code == 422

    r = world.client.post("/api/legal/accept", json={"documents": [{"type": "terms", "version": "2026-03"}]},
                          headers=headers)
    assert r.status_code == 200 and r.json()["needs_terms"] is False
    assert world.client.get("/probe", headers=headers).status_code == 200  # prior access restored
    (entry,) = world.entries(ACTION_LEGAL_ACCEPTED)
    assert entry.actor_id == str(world.user_id)
    assert entry.details["doc_type"] == "terms" and entry.details["version"] == "2026-03"

    assert world.client.post("/api/legal/accept", json={"documents": [{"type": "terms", "version": "2026-03"}]}
                             ).status_code == 401  # signed in only


def test_pii_categories_view(world: World) -> None:
    headers, _ = world.session()
    r = world.client.get("/api/privacy/categories", headers=headers)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    categories = r.json()["categories"]
    assert [c["id"] for c in categories] == list(PII_CATEGORIES)
    assert all(c["purpose"] and c["retention"] for c in categories)
    assert world.client.get("/api/privacy/categories").status_code == 401


def test_export_needs_a_fresh_reauth_and_only_one_open_export(world: World) -> None:
    headers, sid = world.session()
    accept_current(world, headers)

    refused = world.client.post("/api/privacy/exports", headers=headers)
    assert refused.status_code == 403 and refused.json()["error"] == "reauth_required"
    assert world.exports.rows == {}

    world.reauthenticate(sid)
    created = world.client.post("/api/privacy/exports", headers=headers)
    assert created.status_code == 202, created.text
    export = created.json()["export"]
    assert export["status"] == "pending" and export["downloadable"] is False

    second = world.client.post("/api/privacy/exports", headers=headers)
    assert second.status_code == 409 and second.json()["error"] == "export_in_progress"

    listing = world.client.get("/api/privacy/exports", headers=headers).json()
    assert [e["id"] for e in listing["exports"]] == [export["id"]] and listing["export_allowed"] is False
    assert [e.outcome for e in world.entries(ACTION_EXPORT_REQUESTED)] == ["success", "failure"]

    not_ready = world.client.get(f"/api/privacy/exports/{export['id']}/download", headers=headers)
    assert not_ready.status_code == 409 and not_ready.json()["error"] == "export_not_ready"
    missing = world.client.get(f"/api/privacy/exports/{uuid.uuid4()}/download", headers=headers)
    assert missing.status_code == 404


def test_deletion_needs_reauth_and_confirmation_then_signs_the_user_out(world: World) -> None:
    headers, sid = world.session()
    accept_current(world, headers)
    body = {"confirm_irreversible": True}

    refused = world.client.post("/api/privacy/deletions", json=body, headers=headers)
    assert refused.status_code == 403 and refused.json()["error"] == "reauth_required"

    world.reauthenticate(sid)
    unconfirmed = world.client.post("/api/privacy/deletions", json={"confirm_irreversible": False}, headers=headers)
    assert unconfirmed.status_code == 422
    assert unconfirmed.json()["fields"] == [{"name": "confirm_irreversible", "rule": "must_be_true"}]
    assert world.deletions.requests == {}
    assert world.client.get("/api/privacy/deletions", headers=headers).json() == {"deletions": []}

    created = world.client.post("/api/privacy/deletions", json=body, headers=headers)
    assert created.status_code == 202, created.text
    assert created.json()["deletion"]["status"] == "pending" and created.json()["signed_out"] is True
    assert world.stack.accounts.accounts[world.user_id].deletion_state == "pending"
    assert len(world.entries(ACTION_DELETION_REQUESTED)) == 1

    # Every Session was revoked (Security_Event): the same token no longer works.
    assert world.client.get("/api/privacy/deletions", headers=headers).status_code in (401, 403)


def test_cookie_consent_is_recorded_only_where_analytics_is_enabled(world: World) -> None:
    off = world.client.post("/api/privacy/cookie-consent", json={"choice": "accept"})
    assert off.status_code == 404
    assert world.entries(ACTION_COOKIE_CONSENT) == []

    world.legal.analytics_enabled = True
    anonymous = world.client.post("/api/privacy/cookie-consent", json={"choice": "accept"})
    assert anonymous.status_code == 200 and anonymous.json()["choice"] == "accept"
    headers, _ = world.session()
    withdrawn = world.client.post("/api/privacy/cookie-consent", json={"choice": "reject"}, headers=headers)
    assert withdrawn.status_code == 200
    assert world.client.post("/api/privacy/cookie-consent", json={"choice": "maybe"}).status_code == 422

    first, second = world.entries(ACTION_COOKIE_CONSENT)
    assert first.actor_id == ANONYMOUS_ACTOR and first.details["choice"] == "accept"
    assert second.actor_id == str(world.user_id) and second.details["choice"] == "reject"
