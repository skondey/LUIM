"""Access_Gate policy registry (design: ``ddi_ai/access/``; Req 7.8, 7.11).

Default-deny is structural (design decision 3): every route must declare exactly
one :class:`~ddi_ai.access.model.Policy`. A route declares it in one of these ways:

* ``@policy(...)`` on the endpoint, above or below ``@router.get(...)``::

      @router.get("/api/admin/users")
      @policy(roles={ADMIN})
      def list_users(...): ...

* a marker dependency, on the route or on a whole router::

      router = APIRouter(dependencies=[policy_dependency(roles={AUTHOR, ADMIN})])

* any dependency callable carrying a policy via :func:`attach_policy`, used in
  ``dependencies=[...]`` or directly as an endpoint parameter. The gate's
  ``require(policy)`` (task 6.5) uses this hook, so ``Depends(require(P))``
  both declares and enforces ``P``. Nested sub-dependencies are not scanned.
* :func:`attach_policy` on a route object itself, for routes without a
  decoratable endpoint (FastAPI docs routes, ``Mount``). A ``Mount`` covers its
  whole subtree with one policy; routes inside a mounted sub-app are not scanned.

Declaring is not enforcing: this module only records and finds policies.
``decide()`` runs in the gate (task 6.5). The default-deny middleware
(:mod:`ddi_ai.access.middleware`) refuses every matched route that has no
policy, or more than one, with 403.

Startup: :func:`enforce_route_policies` raises :class:`MissingPolicyError` in
dev/test when any route lacks a policy. In prod it logs each route and returns;
the middleware then refuses those routes (wired in task 7.17).

Route traversal uses ``fastapi.routing.iter_route_contexts`` (the helper the
OpenAPI generator uses), because FastAPI 0.14x keeps included routers as
unflattened ``_IncludedRouter`` entries. Older FastAPI flattens
``include_router()`` into ``app.routes``, which is used as is. Frontend
low-priority routes (``app.frontend``) are not covered; the project has none.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from fastapi import Depends
from starlette.routing import Match, Mount, Route, WebSocketRoute

from ddi_ai.access.model import ALL_ROLES, Policy

try:  # FastAPI >= 0.14x: flattens included routers with their prefixes and dependencies.
    from fastapi.routing import iter_route_contexts as _iter_route_contexts
except ImportError:  # pragma: no cover - older FastAPI flattens include_router() itself
    _iter_route_contexts = None

logger = logging.getLogger(__name__)

POLICY_ATTR = "__ddi_access_policy__"
PUBLIC = Policy(public=True)

RouteKind = Literal["http", "websocket", "mount", "other"]
PolicyProblem = Literal["missing_policy", "conflicting_policies"]

T = TypeVar("T")


class PolicyConflictError(TypeError):
    """An object was given a second, different policy."""


class MissingPolicyError(RuntimeError):
    """Startup check failure (dev/test): routes without exactly one policy."""

    def __init__(self, problems: Iterable[RouteEntry]) -> None:
        self.problems = list(problems)
        lines = [f"  - {p.label}: {p.problem}" for p in self.problems]
        super().__init__(
            "every route needs exactly one access policy (Req 7.8); add @policy(...) to:\n" + "\n".join(lines)
        )


# ------------------------------------------------------------------ declaring


def _validate(spec: Policy) -> Policy:
    unknown = set(spec.roles) - set(ALL_ROLES)
    if unknown:
        raise ValueError(f"unknown role(s) in policy: {sorted(unknown)}")
    return spec


def _coerce(spec: Policy | None, fields: dict[str, Any]) -> Policy:
    if spec is not None:
        if fields:
            raise TypeError("pass either a Policy or keyword fields, not both")
        if not isinstance(spec, Policy):
            raise TypeError(f"expected a Policy, got {type(spec).__name__}")
        return _validate(spec)
    if "roles" in fields:
        fields = {**fields, "roles": frozenset(fields["roles"])}
    return _validate(Policy(**fields))


def _describe(target: Any) -> str:
    return getattr(target, "__qualname__", None) or getattr(target, "path", None) or type(target).__name__


def attach_policy(target: T, spec: Policy) -> T:
    """Attach ``spec`` to an endpoint, dependency callable or route object; returns ``target``.

    Raises :class:`PolicyConflictError` if ``target`` already carries a different
    policy object, so a double declaration fails at import time.
    """
    if not isinstance(spec, Policy):
        raise TypeError(f"expected a Policy, got {type(spec).__name__}")
    existing = getattr(target, POLICY_ATTR, None)
    if existing is not None and existing is not spec:
        raise PolicyConflictError(f"{_describe(target)} already declares a different access policy")
    try:
        setattr(target, POLICY_ATTR, _validate(spec))
    except (AttributeError, TypeError) as exc:
        raise TypeError(f"cannot attach an access policy to {_describe(target)}") from exc
    return target


def policy(spec: Policy | None = None, /, **fields: Any) -> Callable[[T], T]:
    """Route decorator declaring the endpoint's policy.

    ``@policy(PUBLIC)``, ``@policy(Policy(...))`` or ``@policy(roles={ADMIN}, production=True)``.
    ``@policy()`` declares the defaults: signed-in, verified, any role, no Entitlement.
    """
    resolved = _coerce(spec, fields)

    def decorate(endpoint: T) -> T:
        return attach_policy(endpoint, resolved)

    return decorate


def policy_dependency(spec: Policy | None = None, /, **fields: Any) -> Any:
    """``Depends(...)`` marker declaring a policy for a route or router (declares only)."""
    resolved = _coerce(spec, fields)

    def declared_access_policy() -> None:
        """Marker: declares the route's Access_Gate policy; the gate enforces it."""
        return None

    attach_policy(declared_access_policy, resolved)
    return Depends(declared_access_policy)


# ------------------------------------------------------------------ route table


@dataclass(frozen=True)
class RouteEntry:
    """One effective route (prefix applied) and its declared policy.

    ``policy`` is ``None`` unless exactly one policy was found; ``problem`` says why.
    """

    path: str
    methods: tuple[str, ...]
    kind: RouteKind
    policy: Policy | None
    problem: PolicyProblem | None

    @property
    def label(self) -> str:
        verbs = ",".join(self.methods) if self.methods else self.kind.upper()
        return f"{verbs} {self.path}"


def _routes_of(source: Any) -> list[Any]:
    """Routes of a FastAPI/Starlette app or router, or an iterable of routes."""
    return list(getattr(source, "routes", source))


def _effective_routes(routes: list[Any]) -> Iterator[tuple[Any, Any]]:
    """Yield ``(matcher, original_route)`` in routing order.

    ``matcher`` has the effective path, methods and dependencies and a pure
    ``matches(scope)``; ``original_route`` is the route object as declared.
    """
    if _iter_route_contexts is None:  # pragma: no cover - older FastAPI
        for route in routes:
            yield route, route
        return
    for context in _iter_route_contexts(routes):
        # Non-API routes inside an included router get a prefixed Starlette copy.
        starlette_route = getattr(context, "starlette_route", None)
        yield (starlette_route if starlette_route is not None else context), context.original_route


def _kind(route: Any) -> RouteKind:
    if isinstance(route, WebSocketRoute):
        return "websocket"
    if isinstance(route, Mount):
        return "mount"
    if isinstance(route, Route):
        return "http"
    return "other"


def _dependency_callables(holder: Any) -> Iterator[Any]:
    for dep in getattr(holder, "dependencies", None) or ():  # route/router-level Depends(...)
        yield getattr(dep, "dependency", None)
    dependant = getattr(holder, "dependant", None)  # route deps + endpoint parameter deps (top level)
    for sub in getattr(dependant, "dependencies", None) or ():
        yield getattr(sub, "call", None)


def _resolve_policy(matcher: Any, original: Any) -> tuple[Policy | None, PolicyProblem | None]:
    found: list[Policy] = []

    def add(candidate: Any) -> None:
        if isinstance(candidate, Policy) and all(candidate is not seen for seen in found):
            found.append(candidate)

    holders = (original, matcher, getattr(original, "endpoint", None), getattr(matcher, "endpoint", None))
    for holder in holders:
        if holder is not None:
            add(getattr(holder, POLICY_ATTR, None))
    for holder in (original, matcher):
        for call in _dependency_callables(holder):
            if call is not None:
                add(getattr(call, POLICY_ATTR, None))

    if not found:
        return None, "missing_policy"
    if len(found) > 1:
        return None, "conflicting_policies"
    return found[0], None


def _entry(matcher: Any, original: Any) -> RouteEntry:
    found, problem = _resolve_policy(matcher, original)
    path = getattr(matcher, "path", None) or getattr(original, "path", None) or "?"
    methods = tuple(sorted(getattr(matcher, "methods", None) or getattr(original, "methods", None) or ()))
    return RouteEntry(path=path, methods=methods, kind=_kind(original), policy=found, problem=problem)


def route_table(source: Any) -> list[RouteEntry]:
    """Every effective route of ``source`` with its policy, in routing order."""
    return [_entry(matcher, original) for matcher, original in _effective_routes(_routes_of(source))]


def match_route(source: Any, scope: dict[str, Any] | Any) -> RouteEntry | None:
    """The route the router would select for ``scope`` (first full match, else first partial).

    ``None`` means no route matches, so the router answers 404 or a slash redirect.
    Does not modify ``scope``.
    """
    partial: tuple[Any, Any] | None = None
    for matcher, original in _effective_routes(_routes_of(source)):
        match, _ = matcher.matches(scope)
        if match == Match.FULL:
            return _entry(matcher, original)
        if match == Match.PARTIAL and partial is None:
            partial = (matcher, original)
    return _entry(*partial) if partial is not None else None


# ------------------------------------------------------------------ startup check


def check_route_policies(source: Any) -> list[RouteEntry]:
    """Routes without exactly one policy (empty list when the table is complete)."""
    return [entry for entry in route_table(source) if entry.problem is not None]


def enforce_route_policies(source: Any, *, profile: str) -> list[RouteEntry]:
    """Startup check (Req 7.8): fail fast outside prod, log in prod.

    Raises :class:`MissingPolicyError` for any profile other than ``prod``. In
    prod, logs each route (method and path only) and returns them; the
    default-deny middleware refuses them with 403.
    """
    problems = check_route_policies(source)
    if not problems:
        return []
    if profile != "prod":
        raise MissingPolicyError(problems)
    for entry in problems:
        logger.error("route %s has %s; the access middleware refuses it with 403", entry.label, entry.problem)
    return problems


__all__ = [
    "POLICY_ATTR",
    "PUBLIC",
    "MissingPolicyError",
    "PolicyConflictError",
    "RouteEntry",
    "attach_policy",
    "check_route_policies",
    "enforce_route_policies",
    "match_route",
    "policy",
    "policy_dependency",
    "route_table",
]
