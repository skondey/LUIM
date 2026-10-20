"""Property 39: Access_Gate default deny (task 6.4).

Generates random FastAPI route tables: HTTP and WebSocket routes, on the app or in
included routers, with no policy, one policy (decorator, route dependency,
endpoint-parameter dependency, router dependency) or conflicting policies. Every
route is then called through ``DefaultDenyMiddleware`` by a random caller (no
credentials, Admin-looking or Learner-looking credentials) and checked against
the expected declaration:

* exactly one policy: the registry reports it and the request reaches the handler;
* none or several: the startup check flags the route, and every request (any
  caller, any method) is refused with 403 ``{"error": "forbidden"}`` (WebSocket:
  closed with 1008) before the handler runs, with no resource data, and audited
  as ``no_policy``.

Unauthenticated subjects are allowed by ``decide()`` only on public policies.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from fastapi import APIRouter, Depends, FastAPI, WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.access.decide import decide
from ddi_ai.access.middleware import WS_POLICY_VIOLATION, AccessRefusal, DefaultDenyMiddleware
from ddi_ai.access.model import ADMIN, ALL_ROLES, AUTHOR, Policy, ResourceFacts, Subject
from ddi_ai.access.registry import (
    PUBLIC,
    MissingPolicyError,
    attach_policy,
    check_route_policies,
    enforce_route_policies,
    policy,
    policy_dependency,
    route_table,
)

FIXED = datetime(2026, 12, 1, 12, 0, 0, 123000, tzinfo=UTC)
SECRET = "resource-data-7f3a"
FORBIDDEN_BODY = {"error": "forbidden"}

# Distinct objects: the registry compares declarations by identity.
POOL: tuple[Policy, ...] = (
    PUBLIC,
    Policy(),
    Policy(roles=frozenset({ADMIN})),
    Policy(roles=frozenset({AUTHOR, ADMIN}), production=True),
)
HTTP_METHODS = ("GET", "POST", "DELETE")
UNREGISTERED_METHOD = "PUT"  # never registered, so always a method mismatch
HTTP_STYLES = ("none", "decorator", "route_dep", "param_dep", "decorator+route_dep")
WS_STYLES = ("none", "decorator")
CALLERS = (
    {},
    {"Authorization": "Bearer admin-token"},
    {"Authorization": "Bearer learner-token"},
    {"Cookie": "ddi_access=admin"},
)


# --- route-table model -------------------------------------------------------------------


@dataclass(frozen=True)
class RouteSpec:
    kind: str  # "http" | "websocket"
    group: int | None  # included router index, or None for the app itself
    param: bool  # path has an {item_id} segment
    methods: tuple[str, ...]
    style: str
    first: int  # POOL index used by the declaration
    second: int  # POOL index of the second declaration (conflict style only)


@dataclass(frozen=True)
class TableSpec:
    router_policies: tuple[int | None, ...]
    routes: tuple[RouteSpec, ...]


def template(table: TableSpec, i: int) -> str:
    spec = table.routes[i]
    prefix = "" if spec.group is None else f"/api/g{spec.group}"
    return f"{prefix}/r{i}" + ("/{item_id}" if spec.param else "")


def url(path: str) -> str:
    return path.replace("{item_id}", "x-7")


def declared(table: TableSpec, spec: RouteSpec) -> set[int]:
    """POOL indices the route declares, router-level ones included."""
    found: set[int] = set()
    if spec.group is not None and table.router_policies[spec.group] is not None:
        found.add(table.router_policies[spec.group])
    if spec.style in ("decorator", "route_dep", "param_dep"):
        found.add(spec.first)
    elif spec.style == "decorator+route_dep":
        found |= {spec.first, spec.second}
    return found


def expected_policy(table: TableSpec, spec: RouteSpec) -> Policy | None:
    found = declared(table, spec)
    return POOL[next(iter(found))] if len(found) == 1 else None


# --- strategies --------------------------------------------------------------------------

pool_index = st.integers(0, len(POOL) - 1)


@st.composite
def tables(draw) -> TableSpec:
    router_policies = tuple(draw(st.lists(st.none() | pool_index, max_size=2)))
    routes = []
    for _ in range(draw(st.integers(1, 5))):
        kind = draw(st.sampled_from(("http", "http", "http", "websocket")))
        if kind == "websocket":
            group, methods = None, ()
            style = draw(st.sampled_from(WS_STYLES))
        else:
            group = draw(st.none() | st.integers(0, len(router_policies) - 1)) if router_policies else None
            methods = tuple(sorted(draw(st.sets(st.sampled_from(HTTP_METHODS), min_size=1))))
            style = draw(st.sampled_from(HTTP_STYLES))
        routes.append(
            RouteSpec(
                kind=kind,
                group=group,
                param=draw(st.booleans()),
                methods=methods,
                style=style,
                first=draw(pool_index),
                second=draw(pool_index),
            )
        )
    return TableSpec(router_policies=router_policies, routes=tuple(routes))


unauthenticated = st.none() | st.builds(
    Subject,
    user_id=st.none(),
    role=st.none() | st.sampled_from(sorted(ALL_ROLES)),
    email_verified=st.booleans(),
    needs_terms=st.booleans(),
    mfa_pending=st.booleans(),
    deletion_pending=st.booleans(),
)


# --- app builder -------------------------------------------------------------------------


@dataclass
class Built:
    app: FastAPI
    calls: list[str] = field(default_factory=list)
    audited: list[AccessRefusal] = field(default_factory=list)


def _policy_param_dependency(spec: Policy):
    def subject_dependency() -> None:  # stands in for require(policy) as an endpoint parameter
        return None

    return attach_policy(subject_dependency, spec)


def _http_endpoint(calls: list[str], label: str, dep):
    if dep is None:

        def endpoint() -> dict[str, str]:
            calls.append(label)
            return {"secret": SECRET}

    else:

        def endpoint(_subject: None = Depends(dep)) -> dict[str, str]:
            calls.append(label)
            return {"secret": SECRET}

    return endpoint


def _ws_endpoint(calls: list[str], label: str):
    async def endpoint(websocket: WebSocket) -> None:
        calls.append(label)
        await websocket.accept()
        await websocket.send_json({"secret": SECRET})
        await websocket.close()

    return endpoint


def build(table: TableSpec) -> Built:
    built = Built(FastAPI(docs_url=None, redoc_url=None, openapi_url=None))
    app = built.app
    routers = [
        APIRouter(prefix=f"/api/g{g}", dependencies=[policy_dependency(POOL[p])] if p is not None else [])
        for g, p in enumerate(table.router_policies)
    ]
    for i, spec in enumerate(table.routes):
        label = f"r{i}"
        local_path = f"/r{i}" + ("/{item_id}" if spec.param else "")
        if spec.kind == "websocket":
            endpoint = _ws_endpoint(built.calls, label)
            if spec.style == "decorator":
                policy(POOL[spec.first])(endpoint)
            app.add_api_websocket_route(local_path, endpoint)
            continue

        dep = _policy_param_dependency(POOL[spec.first]) if spec.style == "param_dep" else None
        endpoint = _http_endpoint(built.calls, label, dep)
        dependencies = []
        if spec.style in ("decorator", "decorator+route_dep"):
            policy(POOL[spec.first])(endpoint)
        if spec.style == "route_dep":
            dependencies = [policy_dependency(POOL[spec.first])]
        elif spec.style == "decorator+route_dep":
            dependencies = [policy_dependency(POOL[spec.second])]
        target = app if spec.group is None else routers[spec.group]
        target.add_api_route(local_path, endpoint, methods=list(spec.methods), dependencies=dependencies)
    for router in routers:
        app.include_router(router)
    app.add_middleware(DefaultDenyMiddleware, audit=built.audited.append, clock=lambda: FIXED)
    return built


# --- property ----------------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 39: Access_Gate default deny
@settings(max_examples=100, deadline=None)
@given(table=tables(), caller=st.sampled_from(CALLERS), anonymous=unauthenticated)
def test_routes_without_exactly_one_policy_are_refused(
    table: TableSpec, caller: dict[str, str], anonymous: Subject | None
) -> None:
    """Every route has an explicit policy or every request to it is refused with 403
    and no data, for any caller including Admin; anonymous callers pass ``decide()``
    only on public policies.

    **Validates: Requirements 7.1, 7.8, 7.11**
    """
    built = build(table)
    paths = [template(table, i) for i in range(len(table.routes))]
    expected = [expected_policy(table, spec) for spec in table.routes]
    unguarded = {path for path, pol in zip(paths, expected) if pol is None}

    # Registry and startup check agree with the declarations (Req 7.8).
    entries = {entry.path: entry for entry in route_table(built.app)}
    for path, spec, pol in zip(paths, table.routes, expected):
        entry = entries[path]
        assert entry.kind == spec.kind
        assert entry.policy is pol
        if pol is None:
            n = len(declared(table, spec))
            assert entry.problem == ("missing_policy" if n == 0 else "conflicting_policies")
        else:
            assert entry.problem is None
            # Unauthenticated subjects are allowed only on public routes (Req 7.1).
            assert decide(anonymous, pol, ResourceFacts(now=FIXED)).allowed is pol.public
    assert {entry.path for entry in check_route_policies(built.app)} == unguarded
    if unguarded:
        with pytest.raises(MissingPolicyError):
            enforce_route_policies(built.app, profile="dev")
    else:
        assert enforce_route_policies(built.app, profile="dev") == []
    assert {entry.path for entry in enforce_route_policies(built.app, profile="prod")} == unguarded

    # Runtime: default deny in front of every handler (Req 7.8, 7.11).
    with TestClient(built.app) as client:
        for i, (path, spec, pol) in enumerate(zip(paths, table.routes, expected)):
            label = f"r{i}"
            if spec.kind == "websocket":
                before = len(built.audited)
                if pol is None:
                    with pytest.raises(WebSocketDisconnect) as exc:
                        with client.websocket_connect(url(path), headers=caller):
                            pass
                    assert exc.value.code == WS_POLICY_VIOLATION
                    assert label not in built.calls
                    assert built.audited[before:] == [
                        AccessRefusal("no_policy", 403, "forbidden", "WEBSOCKET", path, None, FIXED)
                    ]
                else:
                    with client.websocket_connect(url(path), headers=caller) as websocket:
                        assert websocket.receive_json() == {"secret": SECRET}
                    assert built.audited[before:] == []
                continue

            for method in (*spec.methods, UNREGISTERED_METHOD):
                before = len(built.audited)
                calls_before = built.calls.count(label)
                response = client.request(method, url(path), headers=caller)
                if pol is None:
                    assert response.status_code == 403
                    assert response.json() == FORBIDDEN_BODY
                    assert SECRET not in response.text
                    assert built.calls.count(label) == calls_before  # handler never ran
                    assert built.audited[before:] == [
                        AccessRefusal("no_policy", 403, "forbidden", method, path, None, FIXED)
                    ]
                elif method == UNREGISTERED_METHOD:
                    assert response.status_code == 405
                    assert SECRET not in response.text
                    assert built.calls.count(label) == calls_before
                    assert built.audited[before:] == []
                else:
                    # Enforcing the declared policy is the gate's job (task 6.5); the
                    # middleware lets a declared route through to it.
                    assert response.status_code == 200
                    assert response.json() == {"secret": SECRET}
                    assert built.calls.count(label) == calls_before + 1
                    assert built.audited[before:] == []

        # Unmatched paths are left to the router (404) and carry no data.
        response = client.get("/nowhere", headers=caller)
        assert response.status_code == 404
        assert SECRET not in response.text
