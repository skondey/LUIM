"""Access_Gate policy registry and default-deny middleware (Req 7.8, 7.11, 12.3, 13.6).

Offline: tiny FastAPI apps + TestClient. The gate itself (task 6.5) is stood in
for by ``gate_stub``, which refuses like ``decide()`` does for a wrong role.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient
from starlette.routing import Mount

from ddi_ai.access.middleware import (
    AUDIT_LOGGER,
    WS_POLICY_VIOLATION,
    AccessRefusal,
    DefaultDenyMiddleware,
    record_refusal,
)
from ddi_ai.access.model import ADMIN, AUTHOR, Deny, Policy
from ddi_ai.access.registry import (
    PUBLIC,
    MissingPolicyError,
    PolicyConflictError,
    attach_policy,
    check_route_policies,
    enforce_route_policies,
    policy,
    policy_dependency,
    route_table,
)

FIXED = datetime(2026, 12, 1, 12, 0, 0, 123000, tzinfo=UTC)
ADMIN_ONLY = Policy(roles=frozenset({ADMIN}))
SIGNED_IN = Policy()
UNGUARDED = {"/no-policy", "/api/open/leak", "/ws/closed"}


def gate_stub(request: Request) -> None:
    """A Learner on an Admin route: decide() gives Deny(403, audit=True)."""
    record_refusal(request, Deny(403, "forbidden", audit=True), user_id="learner-1")
    raise HTTPException(status_code=403, detail="forbidden")


def current_subject() -> str:
    """Stands in for ``require(policy)`` used as an endpoint parameter."""
    return "learner-1"


attach_policy(current_subject, SIGNED_IN)


@dataclass
class Harness:
    app: FastAPI
    calls: list[str] = field(default_factory=list)
    audited: list[AccessRefusal] = field(default_factory=list)

    def client(self) -> TestClient:
        return TestClient(self.app)


def build(*, middleware: bool = True, audit=None) -> Harness:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    h = Harness(app)

    @app.get("/public")
    @policy(PUBLIC)
    def public() -> dict[str, bool]:
        h.calls.append("public")
        return {"ok": True}

    @policy(ADMIN_ONLY)  # above the route decorator works too
    @app.get("/admin/users/{user_id}", dependencies=[Depends(gate_stub)])
    def admin_user(user_id: str) -> dict[str, str]:
        h.calls.append("admin")
        return {"id": user_id}

    @app.get("/me")
    def me(subject: str = Depends(current_subject)) -> dict[str, str]:
        return {"subject": subject}

    @app.api_route("/no-policy", methods=["GET", "POST"])
    def unguarded() -> dict[str, str]:
        h.calls.append("unguarded")
        return {"secret": "data"}

    things = APIRouter(prefix="/api/things", dependencies=[policy_dependency(roles={AUTHOR, ADMIN})])

    @things.get("/{thing_id}")
    def thing(thing_id: int) -> dict[str, int]:
        return {"id": thing_id}

    app.include_router(things)

    open_router = APIRouter(prefix="/api/open")

    @open_router.get("/ping", dependencies=[policy_dependency(public=True)])
    def ping() -> dict[str, str]:
        return {"pong": "yes"}

    @open_router.get("/leak")
    def leak() -> dict[str, str]:
        h.calls.append("leak")
        return {"secret": "data"}

    app.include_router(open_router)

    @app.websocket("/ws/open")
    @policy(PUBLIC)
    async def ws_open(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_json({"ok": True})
        await websocket.close()

    @app.websocket("/ws/closed")
    async def ws_closed(websocket: WebSocket) -> None:
        h.calls.append("ws_closed")
        await websocket.accept()
        await websocket.send_json({"secret": "data"})
        await websocket.close()

    if middleware:
        app.add_middleware(DefaultDenyMiddleware, audit=audit or h.audited.append, clock=lambda: FIXED)
    return h


# ------------------------------------------------------------------ registry


def test_route_table_finds_each_declaration_style() -> None:
    table = {entry.path: entry for entry in route_table(build().app)}

    assert table["/public"].policy is PUBLIC
    assert table["/admin/users/{user_id}"].policy == ADMIN_ONLY
    assert table["/me"].policy is SIGNED_IN  # endpoint-parameter dependency
    assert table["/api/things/{thing_id}"].policy.roles == frozenset({AUTHOR, ADMIN})  # router dependency
    assert table["/api/open/ping"].policy.public  # route dependency in an included router
    assert table["/ws/open"].kind == "websocket" and table["/ws/open"].policy is PUBLIC
    for path in UNGUARDED:
        assert table[path].policy is None
        assert table[path].problem == "missing_policy"


def test_check_lists_only_routes_without_a_policy() -> None:
    assert {entry.path for entry in check_route_policies(build().app)} == UNGUARDED


@pytest.mark.parametrize("profile", ["dev", "test"])
def test_startup_check_fails_fast_outside_prod(profile: str) -> None:
    with pytest.raises(MissingPolicyError) as exc:
        enforce_route_policies(build().app, profile=profile)
    assert {p.path for p in exc.value.problems} == UNGUARDED
    assert "/api/open/leak" in str(exc.value)


def test_startup_check_logs_in_prod(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR, logger="ddi_ai.access.registry"):
        problems = enforce_route_policies(build().app, profile="prod")
    assert {p.path for p in problems} == UNGUARDED
    assert "/no-policy" in caplog.text


def test_startup_check_passes_when_every_route_has_a_policy() -> None:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/only")
    @policy(PUBLIC)
    def only() -> None:
        return None

    assert enforce_route_policies(app, profile="dev") == []


def test_conflicting_policies_are_a_problem_and_refused() -> None:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    router = APIRouter(dependencies=[policy_dependency(roles={ADMIN})])

    @router.get("/both")
    @policy(PUBLIC)
    def both() -> dict[str, str]:
        return {"secret": "data"}

    app.include_router(router)
    app.add_middleware(DefaultDenyMiddleware, audit=lambda refusal: None)

    (problem,) = check_route_policies(app)
    assert problem.path == "/both" and problem.problem == "conflicting_policies"
    response = TestClient(app).get("/both")
    assert response.status_code == 403
    assert response.json() == {"error": "forbidden"}


def test_declaration_errors_fail_at_import_time() -> None:
    with pytest.raises(TypeError):
        policy(PUBLIC, roles={ADMIN})
    with pytest.raises(ValueError, match="superuser"):
        policy(roles={"superuser"})

    def endpoint() -> None:
        return None

    policy(PUBLIC)(endpoint)
    policy(PUBLIC)(endpoint)  # same object again is fine
    with pytest.raises(PolicyConflictError):
        policy(ADMIN_ONLY)(endpoint)


# ------------------------------------------------------------------ middleware


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_route_without_policy_is_refused_with_no_data(method: str) -> None:
    h = build()
    response = h.client().request(method, "/no-policy")

    assert response.status_code == 403
    assert response.json() == {"error": "forbidden"}
    assert "secret" not in response.text
    assert h.calls == []  # handler never ran
    assert h.audited == [AccessRefusal("no_policy", 403, "forbidden", method, "/no-policy", None, FIXED)]


def test_route_without_policy_in_included_router_is_refused() -> None:
    h = build()
    response = h.client().get("/api/open/leak", headers={"Authorization": "Bearer admin-token"})

    assert response.status_code == 403
    assert response.json() == {"error": "forbidden"}
    assert h.calls == []
    assert [r.route for r in h.audited] == ["/api/open/leak"]


def test_routes_with_a_policy_pass_through() -> None:
    h = build()
    client = h.client()

    assert client.get("/public").json() == {"ok": True}
    assert client.get("/me").json() == {"subject": "learner-1"}
    assert client.get("/api/things/7").json() == {"id": 7}
    assert client.get("/api/open/ping").json() == {"pong": "yes"}
    assert h.audited == []


def test_unmatched_and_wrong_method_are_left_to_the_router() -> None:
    h = build()
    client = h.client()

    assert client.get("/nowhere").status_code == 404
    assert client.delete("/public").status_code == 405  # route has a policy
    assert client.delete("/no-policy").status_code == 403  # route has none
    assert [r.reason for r in h.audited] == ["no_policy"]


def test_role_refusal_is_audited_with_user_route_and_time() -> None:
    h = build()
    response = h.client().get("/admin/users/u-2")

    assert response.status_code == 403
    assert "u-2" not in response.text
    assert h.calls == []
    assert h.audited == [
        AccessRefusal("role", 403, "forbidden", "GET", "/admin/users/{user_id}", "learner-1", FIXED)
    ]


def test_only_audited_denials_are_recorded() -> None:
    scope: dict = {"type": "http", "method": "GET"}
    assert record_refusal(scope, Deny(404, "not_found"), user_id="u") is False
    assert record_refusal(scope, Deny(401, "authentication_required"), user_id=None) is False


def test_role_refusal_without_middleware_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    h = build(middleware=False)
    with caplog.at_level(logging.WARNING, logger=AUDIT_LOGGER):
        assert h.client().get("/admin/users/u-2").status_code == 403
    assert "reason=role" in caplog.text
    assert "user_id=learner-1" in caplog.text
    assert "route=/admin/users/{user_id}" in caplog.text


def test_default_sink_logs_refusals(caplog: pytest.LogCaptureFixture) -> None:
    app = build(middleware=False).app
    app.add_middleware(DefaultDenyMiddleware)
    with caplog.at_level(logging.WARNING, logger=AUDIT_LOGGER):
        assert TestClient(app).get("/no-policy").status_code == 403
    assert "reason=no_policy" in caplog.text
    assert "route=/no-policy" in caplog.text


def test_failing_sink_keeps_the_refusal() -> None:
    def broken(refusal: AccessRefusal) -> None:
        raise RuntimeError("audit store down")

    client = build(audit=broken).client()
    assert client.get("/no-policy").status_code == 403
    assert client.get("/admin/users/u-2").status_code == 403


def test_async_sink_is_awaited() -> None:
    seen: list[AccessRefusal] = []

    async def sink(refusal: AccessRefusal) -> None:
        seen.append(refusal)

    assert build(audit=sink).client().get("/no-policy").status_code == 403
    assert [r.reason for r in seen] == ["no_policy"]


def test_websocket_without_policy_is_closed_before_accept() -> None:
    h = build()
    client = h.client()

    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws/closed"):
            pass
    assert exc.value.code == WS_POLICY_VIOLATION
    assert h.calls == []
    assert h.audited[0].method == "WEBSOCKET" and h.audited[0].route == "/ws/closed"

    with client.websocket_connect("/ws/open") as websocket:
        assert websocket.receive_json() == {"ok": True}


def test_mount_needs_its_own_policy() -> None:
    async def raw(scope, receive, send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"file"})

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/files", raw)
    app.add_middleware(DefaultDenyMiddleware, audit=lambda refusal: None)
    client = TestClient(app)

    assert client.get("/files/a.txt").status_code == 403
    attach_policy(next(r for r in app.routes if isinstance(r, Mount)), PUBLIC)
    assert client.get("/files/a.txt").text == "file"
