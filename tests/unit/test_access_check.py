"""SPA navigation access check (task 6.9; Req 6.3, 7.5, 7.11, 17.9, 22.7).

Offline: a tiny FastAPI app with the access router, a Gate whose ``dev_subject``
stands in for the authenticated caller, and a fake catalogue.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from luim.access.gate import AccessDenied, Gate, RequiredScope, access_denied_handler
from luim.access.model import ADMIN, ANONYMOUS, AUTHOR, LEARNER, Entitlement, Scope, Subject
from luim.access.registry import PUBLIC, check_route_policies, route_table
from luim.api.routers.access import (
    ADMIN_PAGE,
    COURSE_PAGE,
    PROGRAM_BUILDER_PAGE,
    PUBLIC_PAGE,
    TERMS_ACCEPT_PAGE,
    InvalidRouteError,
    OwnedCourse,
    SpaRoute,
    build_route_table,
    check_route,
    get_access_catalogue,
    normalise_route,
    resolve_route,
    router,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
LEARNER_ID = "11111111-1111-4111-8111-111111111111"
OTHER_ID = "22222222-2222-4222-8222-222222222222"
ADMIN_ID = "33333333-3333-4333-8333-333333333333"
AUTHOR_ID = "44444444-4444-4444-8444-444444444444"


class FakeCatalogue:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.error: Exception | None = None

    def course(self, slug: str) -> RequiredScope | OwnedCourse | None:
        self.calls.append(slug)
        if self.error is not None:
            raise self.error
        if slug == "my-program":
            return OwnedCourse(owner_id=LEARNER_ID)
        if slug == "missing":
            return None
        return RequiredScope(Scope.course(slug), plan_ref=f"plan-{slug}")

    def program_builder(self) -> RequiredScope:
        self.calls.append("program_builder")
        return RequiredScope(Scope.program_builder(), plan_ref="builder plan/1")


def learner(**fields: Any) -> Subject:
    return Subject(**{"user_id": LEARNER_ID, "role": LEARNER, "email_verified": True, **fields})


AUTHOR_SUBJECT = Subject(user_id=AUTHOR_ID, role=AUTHOR, email_verified=True)
ADMIN_SUBJECT = Subject(user_id=ADMIN_ID, role=ADMIN, email_verified=True)


def build_app(subject: Subject | None, catalogue: FakeCatalogue | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_exception_handler(AccessDenied, access_denied_handler)
    app.include_router(router)
    if subject is not None:
        # dev_subject replaces token authentication; verifier/accounts are never used.
        app.state.access_gate = Gate(verifier=object(), accounts=object(), dev_subject=subject, clock=lambda: NOW)
    if catalogue is not None:
        app.dependency_overrides[get_access_catalogue] = lambda: catalogue
    return app


def check(subject: Subject | None, route: str, catalogue: FakeCatalogue | None = None) -> Any:
    client = TestClient(build_app(subject, catalogue or FakeCatalogue()))
    return client.get("/api/access/check", params={"route": route})


def answer(subject: Subject | None, route: str, catalogue: FakeCatalogue | None = None) -> dict[str, Any]:
    resp = check(subject, route, catalogue)
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    return resp.json()


def refused(reason: str, redirect: str | None) -> dict[str, Any]:
    return {"allow": False, "reason": reason, "redirect": redirect}


ALLOW = {"allow": True}


# ------------------------------------------------------------------ registry


def test_endpoint_declares_public_policy() -> None:
    app = build_app(None)
    assert check_route_policies(app) == []
    policies = {entry.path: entry.policy for entry in route_table(app)}
    assert policies["/api/access/check"] is PUBLIC


# ------------------------------------------------------------------ route table


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/", "/"),
        ("/courses/docker/", "/courses/docker"),
        ("/courses/docker?tab=lessons#s01", "/courses/docker"),
        ("/profiles/1f0c-9a/verify", "/profiles/1f0c-9a/verify"),
    ],
)
def test_normalise_route(raw: str, expected: str) -> None:
    assert normalise_route(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["courses", "//evil.example/x", "https://evil.example/", "/a//b", "/a/../b", "/a/./b", "/a%2Fb", "/a\\b", "/ä"],
)
def test_normalise_route_rejects_non_paths(raw: str) -> None:
    with pytest.raises(InvalidRouteError):
        normalise_route(raw)


@pytest.mark.parametrize(
    ("path", "policy", "params"),
    [
        ("/courses/new", PROGRAM_BUILDER_PAGE, {}),
        ("/courses/docker", COURSE_PAGE, {"slug": "docker"}),
        ("/legal/accept", TERMS_ACCEPT_PAGE, {}),
        ("/legal/privacy", PUBLIC_PAGE, {"type": "privacy"}),
        ("/admin", ADMIN_PAGE, {"*": ""}),
        ("/admin/users/42", ADMIN_PAGE, {"*": "users/42"}),
    ],
)
def test_most_specific_route_wins(path: str, policy: Any, params: dict[str, str]) -> None:
    resolved = resolve_route(path)
    assert resolved is not None
    assert resolved[0].policy is policy
    assert resolved[1] == params


def test_unknown_routes_do_not_resolve() -> None:
    assert resolve_route("/secret/page") is None
    assert resolve_route("/courses/docker/lessons") is None


def test_ambiguous_table_is_rejected() -> None:
    with pytest.raises(ValueError, match="ambiguous"):
        build_route_table([SpaRoute("/a/:x", PUBLIC_PAGE), SpaRoute("/a/:y", PUBLIC_PAGE)])
    with pytest.raises(ValueError):
        SpaRoute("/a/*/b", PUBLIC_PAGE)


# ------------------------------------------------------------------ redirects


def test_anonymous_is_sent_to_sign_in_without_lookups() -> None:
    catalogue = FakeCatalogue()
    assert answer(None, "/pricing", catalogue) == ALLOW
    assert answer(None, "/legal/terms", catalogue) == ALLOW
    assert answer(None, "/courses", catalogue) == refused("authentication_required", "/sign-in")
    assert answer(None, "/courses/docker", catalogue) == refused("authentication_required", "/sign-in")
    assert answer(None, "/verify-pending", catalogue) == refused("authentication_required", "/sign-in")
    assert catalogue.calls == []


def test_unverified_email_goes_to_verify_pending() -> None:
    subject = learner(email_verified=False)
    assert answer(subject, "/courses") == refused("email_verification_required", "/verify-pending")
    assert answer(subject, "/verify-pending") == ALLOW
    assert answer(subject, "/pricing") == ALLOW


def test_mfa_enrolment_pending_goes_to_mfa_enrol() -> None:
    subject = Subject(user_id=AUTHOR_ID, role=AUTHOR, email_verified=True, mfa_pending=True)
    assert answer(subject, "/profiles") == refused("mfa_enrolment_required", "/mfa/enrol")
    assert answer(subject, "/mfa/enrol") == ALLOW


def test_terms_pending_goes_to_legal_accept() -> None:
    subject = learner(needs_terms=True)
    assert answer(subject, "/courses") == refused("terms_acceptance_required", "/legal/accept")
    assert answer(subject, "/legal/accept") == ALLOW
    assert answer(subject, "/legal/terms") == ALLOW


@pytest.mark.parametrize("mfa_pending", [False, True])
@pytest.mark.parametrize("email_verified", [False, True])
@pytest.mark.parametrize("needs_terms", [False, True])
def test_account_state_redirects_never_loop(mfa_pending: bool, email_verified: bool, needs_terms: bool) -> None:
    subject = Subject(
        user_id=AUTHOR_ID, role=AUTHOR, email_verified=email_verified, mfa_pending=mfa_pending, needs_terms=needs_terms
    )
    route, visited = "/profiles", []
    for _ in range(4):
        result = check_route(subject, route, FakeCatalogue(), NOW)
        if result.allow:
            break
        assert result.redirect is not None
        visited.append(route)
        route = result.redirect
        assert route not in visited
    else:
        pytest.fail(f"redirect chain did not settle: {visited}")


# ------------------------------------------------------------------ Entitlements (Req 7.5)


def test_missing_entitlement_redirects_to_pricing_with_plan() -> None:
    assert answer(learner(), "/courses/docker") == refused("payment_required", "/pricing?plan=plan-docker")
    assert answer(learner(), "/courses/new") == refused("payment_required", "/pricing?plan=builder%20plan%2F1")


def test_default_catalogue_fails_closed_without_plan_ref() -> None:
    client = TestClient(build_app(learner()))  # no catalogue override
    body = client.get("/api/access/check", params={"route": "/courses/docker"}).json()
    assert body == refused("payment_required", "/pricing")


def test_active_entitlement_allows_until_it_expires() -> None:
    course = Entitlement(Scope.course("docker"), valid_from=NOW - timedelta(days=1), valid_until=NOW + timedelta(days=1))
    expired = Entitlement(Scope.course("docker"), valid_until=NOW)
    everything = Entitlement(Scope.all_catalogue())
    builder = Entitlement(Scope.program_builder())
    assert answer(learner(entitlements=frozenset({course})), "/courses/docker") == ALLOW
    assert answer(learner(entitlements=frozenset({everything})), "/courses/docker") == ALLOW
    assert answer(learner(entitlements=frozenset({builder})), "/courses/new") == ALLOW
    assert answer(learner(entitlements=frozenset({expired})), "/courses/docker")["redirect"] == "/pricing?plan=plan-docker"
    assert answer(learner(entitlements=frozenset({everything})), "/courses/new")["reason"] == "payment_required"


def test_roles_bypass_where_the_design_says() -> None:
    assert answer(AUTHOR_SUBJECT, "/courses/new") == ALLOW  # production by role (Req 7.9)
    assert answer(AUTHOR_SUBJECT, "/courses/docker")["reason"] == "payment_required"  # viewing is not production
    assert answer(ADMIN_SUBJECT, "/courses/docker") == ALLOW


def test_custom_courses_are_owner_only() -> None:
    assert answer(learner(), "/courses/my-program") == ALLOW
    other = Subject(user_id=OTHER_ID, role=LEARNER, email_verified=True)
    assert answer(other, "/courses/my-program") == refused("not_found", None)
    assert answer(ADMIN_SUBJECT, "/courses/my-program") == ALLOW
    assert answer(learner(), "/courses/missing") == refused("not_found", None)


# ------------------------------------------------------------------ roles and default deny


def test_role_pages() -> None:
    assert answer(learner(), "/admin/users") == refused("forbidden", None)
    assert answer(learner(), "/profiles") == refused("forbidden", None)
    assert answer(AUTHOR_SUBJECT, "/profiles/abc/verify") == ALLOW
    assert answer(ADMIN_SUBJECT, "/admin/users") == ALLOW


def test_unknown_routes_are_denied_for_everyone() -> None:
    assert answer(None, "/secret") == refused("authentication_required", "/sign-in")
    assert answer(learner(), "/secret") == refused("forbidden", None)
    assert answer(ADMIN_SUBJECT, "/secret") == refused("forbidden", None)


def test_orphaned_and_deletion_pending_accounts_get_no_redirect() -> None:
    assert answer(Subject(user_id=LEARNER_ID, role=None, email_verified=True), "/courses") == refused(
        "role_unassigned", None
    )
    assert answer(learner(deletion_pending=True), "/courses") == refused("account_deletion_pending", None)


# ------------------------------------------------------------------ errors


def test_invalid_route_is_422() -> None:
    resp = check(learner(), "//evil.example/")
    assert resp.status_code == 422
    assert resp.json() == {"error": "invalid_route"}


def test_catalogue_failure_is_503() -> None:
    catalogue = FakeCatalogue()
    catalogue.error = ConnectionError("db down")
    resp = check(learner(), "/courses/docker", catalogue)
    assert resp.status_code == 503
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert body["error"] == "service_unavailable"
    assert body["message"] == "Access checks are temporarily unavailable."
    assert body["request_id"]
    assert "db down" not in resp.text


def test_anonymous_constant_is_what_no_gate_yields() -> None:
    assert check_route(ANONYMOUS, "/courses", FakeCatalogue(), NOW).body() == refused(
        "authentication_required", "/sign-in"
    )
