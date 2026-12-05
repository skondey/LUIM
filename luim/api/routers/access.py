"""SPA navigation access check (task 6.9; design: Access_Gate; Req 6.3, 7.5, 7.11, 17.9, 22.7).

``GET /api/access/check?route=/courses/docker`` lets the dashboard's
``RequireAccess`` wrapper ask, before a page renders, whether the caller may
open it. The answer is always ``200`` with one of:

* ``{"allow": true}``
* ``{"allow": false, "reason": <deny code>, "redirect": <target or null>}``

Redirects by reason:

* ``authentication_required`` -> ``/sign-in`` (Req 7.11)
* ``mfa_enrolment_required`` -> ``/mfa/enrol`` (Req 17.9)
* ``email_verification_required`` -> ``/verify-pending`` (Req 6.3)
* ``terms_acceptance_required`` -> ``/legal/accept`` (Req 22.7)
* ``payment_required`` -> ``/pricing?plan=<plan id>``, or ``/pricing`` when no
  Plan is known (Req 7.5)

Every other refusal (``forbidden``, ``role_unassigned``,
``account_deletion_pending``, ``not_found``) has ``redirect: null``; the SPA
shows its access-denied or not-found page. Malformed routes get 422
``invalid_route``; a failing catalogue lookup gets 503 ``service_unavailable``.

The decision is the pure :func:`~luim.access.decide.decide` the API uses,
over :data:`SPA_ROUTES`, a declared table of dashboard route patterns
(React Router syntax: ``:param`` segments and a trailing ``*``). The most
specific match wins (static segments beat parameters, which beat ``*``), so
``/courses/new`` beats ``/courses/:slug``. Unknown routes get
:data:`DENY_ALL` (no role allowed): anonymous callers are sent to sign-in and
everyone else, Admins included, is refused (default deny, Req 7.8). New pages
must be added to the table.

The account-state pages waive their own gate and every later one, so redirects
never loop: ``/verify-pending`` waives MFA, verification and terms;
``/mfa/enrol`` waives MFA and terms; ``/legal/accept`` waives terms.

Catalogue lookups run only after the caller has passed
authentication and account state, like the Gate. Customized-course creation uses
its server-side verified-account policy and does not turn this rendering hint
into authorization. This answer only decides what the SPA renders: every API
call the page makes is still enforced by the Gate.

The endpoint is public (``require(PUBLIC)``, declared in the policy registry):
a missing, invalid or revoked token makes the caller anonymous.

Integration hook: :func:`get_access_catalogue` answers course lookups. The
Program_Builder resolver remains available for catalogue integrations that need
it, but customized-course creation does not require that entitlement.
:func:`luim.api.main.create_app` overrides it with
:class:`luim.api.catalogue.ConfigCatalogue` (Plan refs from ``billing.plans``).
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Annotated, Any, Protocol
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from luim.access.decide import (
    AUTHENTICATION_REQUIRED,
    EMAIL_VERIFICATION_REQUIRED,
    MFA_ENROLMENT_REQUIRED,
    NOT_FOUND,
    PAYMENT_REQUIRED,
    TERMS_ACCEPTANCE_REQUIRED,
    decide,
)
from luim.access.gate import SERVICE_UNAVAILABLE, Gate, RequiredScope, get_gate, require
from luim.access.model import ADMIN, AUTHOR, Deny, Policy, ResourceFacts, Scope, Subject
from luim.access.registry import PUBLIC
from luim.api.policies import COURSE_CREATION
from luim.api.routers.courses import course_requirement as api_course_requirement

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/access", tags=["access"])

MAX_ROUTE_CHARS = 2048
INVALID_ROUTE = "invalid_route"

# Redirect targets (SPA Public_Pages and account-state pages).
SIGN_IN_PATH = "/sign-in"
VERIFY_PENDING_PATH = "/verify-pending"
PRICING_PATH = "/pricing"
TERMS_ACCEPT_PATH = "/legal/accept"
MFA_ENROL_PATH = "/mfa/enrol"

REDIRECTS: Mapping[str, str] = {
    AUTHENTICATION_REQUIRED: SIGN_IN_PATH,
    MFA_ENROLMENT_REQUIRED: MFA_ENROL_PATH,
    EMAIL_VERIFICATION_REQUIRED: VERIFY_PENDING_PATH,
    TERMS_ACCEPTANCE_REQUIRED: TERMS_ACCEPT_PATH,
}

# Unreserved URL characters only (RFC 3986): slugs, UUIDs and static words.
_SEGMENT = re.compile(r"[A-Za-z0-9._~-]+")
_PARAM = re.compile(r":[A-Za-z_][A-Za-z0-9_]*")
SPLAT = "*"


# ------------------------------------------------------------------ catalogue hook


@dataclass(frozen=True)
class OwnedCourse:
    """A custom course: only its owner (and Admins) may open it; no Entitlement (design: Catalogue)."""

    owner_id: str | None


class AccessCatalogue(Protocol):
    """Lookups for Entitlement-scoped pages. Implementations may block (run in a thread).

    ``LookupError`` / ``ValueError`` mean "not found"; any other error gives 503.
    """

    def course(self, slug: str) -> RequiredScope | OwnedCourse | None:
        """Catalogue course: its scope, Plan ref and whether a Preview_Lesson lets the page render.
        Custom course: :class:`OwnedCourse`. Unknown slug: ``None``."""
        ...

    def program_builder(self) -> RequiredScope:
        """The Program_Builder scope and the Plan that grants it."""
        ...


class DefaultCatalogue:
    """Fail-closed default until task 7.17: every slug needs its own course Entitlement."""

    def course(self, slug: str) -> RequiredScope | OwnedCourse | None:
        return RequiredScope(Scope.course(slug))

    def program_builder(self) -> RequiredScope:
        return RequiredScope(Scope.program_builder())


_DEFAULT_CATALOGUE = DefaultCatalogue()


def get_access_catalogue() -> AccessCatalogue:
    return _DEFAULT_CATALOGUE


# Requirement resolvers for SPA pages. Stored in ``Policy.entitlement`` so that
# ``decide`` fails closed when a page needs an Entitlement but no scope resolves.
Requirement = Callable[[Mapping[str, str], AccessCatalogue], Any]


def course_requirement(params: Mapping[str, str], catalogue: AccessCatalogue) -> Any:
    return catalogue.course(params["slug"])


def program_builder_requirement(params: Mapping[str, str], catalogue: AccessCatalogue) -> Any:
    return catalogue.program_builder()


# ------------------------------------------------------------------ page policies

PUBLIC_PAGE = PUBLIC
SIGNED_IN_PAGE = Policy()
VERIFY_PENDING_PAGE = Policy(allow_unverified=True, allow_mfa_pending=True, allow_terms_pending=True)
MFA_ENROL_PAGE = Policy(allow_mfa_pending=True, allow_terms_pending=True)
TERMS_ACCEPT_PAGE = Policy(allow_terms_pending=True)
# Voice studio, course production and editing: Authors and Admins by role (Req 7.9).
STUDIO_PAGE = Policy(roles=frozenset({AUTHOR, ADMIN}), production=True)
ADMIN_PAGE = Policy(roles=frozenset({ADMIN}))
# Learner viewing: Entitlement for the course (Authors are not bypassed, Req 7.2, 7.9).
COURSE_PAGE = Policy(entitlement=course_requirement)
# New program: every verified, account-eligible role may create a customized course.
PROGRAM_BUILDER_PAGE = COURSE_CREATION
# Unknown routes: no role may open them (Req 7.8).
DENY_ALL = Policy(roles=frozenset())

# API policy of the per-course learning routes (luim task 5.7, design Part D): the resolver of
# ``COURSE_CONTENT`` (an Entitlement for ``{slug}``, the Plan ref for 402), with the Author and
# Admin role bypass of a production policy (decide steps 9-11). Those routes have no ``{path}``,
# so a Preview_Lesson never grants Course_Progress, completions or events (Req 16.2).
COURSE_VIEW = Policy(entitlement=api_course_requirement, production=True)


# ------------------------------------------------------------------ route table


def _segment_kind(segment: str) -> int:
    """2 = static, 1 = ``:param``, 0 = ``*``."""
    if segment == SPLAT:
        return 0
    if _PARAM.fullmatch(segment):
        return 1
    if _SEGMENT.fullmatch(segment) and segment not in {".", ".."}:
        return 2
    raise ValueError(f"invalid route pattern segment: {segment!r}")


@dataclass(frozen=True)
class SpaRoute:
    """One dashboard route pattern and its policy."""

    pattern: str
    policy: Policy
    segments: tuple[str, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.pattern.startswith("/"):
            raise ValueError(f"route pattern must start with '/': {self.pattern!r}")
        segments = tuple(s for s in self.pattern[1:].split("/") if s != "") if self.pattern != "/" else ()
        if "/".join(segments) != self.pattern[1:].rstrip("/"):
            raise ValueError(f"empty segment in route pattern: {self.pattern!r}")
        kinds = [_segment_kind(s) for s in segments]
        if 0 in kinds[:-1]:
            raise ValueError(f"'*' must be the last segment: {self.pattern!r}")
        object.__setattr__(self, "segments", segments)

    @property
    def shape(self) -> tuple[str, ...]:
        """Pattern with parameter names erased (two routes with one shape are ambiguous)."""
        return tuple(":" if _segment_kind(s) == 1 else s for s in self.segments)

    @property
    def specificity(self) -> tuple[int, int, int]:
        kinds = [_segment_kind(s) for s in self.segments]
        return kinds.count(2), kinds.count(1), 0 if 0 in kinds else 1

    def match(self, parts: tuple[str, ...]) -> dict[str, str] | None:
        """Path parameters if ``parts`` (a normalised path's segments) match, else ``None``."""
        params: dict[str, str] = {}
        for index, segment in enumerate(self.segments):
            if segment == SPLAT:
                params["*"] = "/".join(parts[index:])
                return params
            if index >= len(parts):
                return None
            if segment.startswith(":"):
                params[segment[1:]] = parts[index]
            elif segment != parts[index]:
                return None
        return params if len(parts) == len(self.segments) else None


def build_route_table(routes: Iterable[SpaRoute]) -> tuple[SpaRoute, ...]:
    """Validate ``routes`` (no two with the same shape) and return them as a tuple."""
    table = tuple(routes)
    seen: dict[tuple[str, ...], str] = {}
    for route in table:
        if route.shape in seen:
            raise ValueError(f"ambiguous SPA routes: {seen[route.shape]!r} and {route.pattern!r}")
        seen[route.shape] = route.pattern
    return table


SPA_ROUTES: tuple[SpaRoute, ...] = build_route_table(
    [
        # Public_Pages (Glossary): pricing, sign-up, sign-in, verification, password reset,
        # the catalogue and the legal documents.
        SpaRoute("/sign-in", PUBLIC_PAGE),
        SpaRoute("/login", PUBLIC_PAGE),
        SpaRoute("/sign-up", PUBLIC_PAGE),
        SpaRoute("/verify", PUBLIC_PAGE),
        SpaRoute("/reset", PUBLIC_PAGE),
        SpaRoute("/reset/complete", PUBLIC_PAGE),
        SpaRoute("/reset-password", PUBLIC_PAGE),  # old path; the SPA redirects it to /reset
        SpaRoute("/pricing", PUBLIC_PAGE),
        SpaRoute("/catalogue", PUBLIC_PAGE),
        SpaRoute("/legal/:type", PUBLIC_PAGE),
        # Account-state pages (redirect targets).
        SpaRoute(VERIFY_PENDING_PATH, VERIFY_PENDING_PAGE),
        SpaRoute(MFA_ENROL_PATH, MFA_ENROL_PAGE),
        SpaRoute(TERMS_ACCEPT_PATH, TERMS_ACCEPT_PAGE),
        # Signed-in pages (objects on them are owner-checked by their APIs).
        # "/" is the signed-in Home view (luim Req 8.7, design decision p).
        SpaRoute("/", SIGNED_IN_PAGE),
        SpaRoute("/certificates", SIGNED_IN_PAGE),
        SpaRoute("/saved", SIGNED_IN_PAGE),
        SpaRoute("/settings", SIGNED_IN_PAGE),
        SpaRoute("/settings/branding", SIGNED_IN_PAGE),
        SpaRoute("/assistant", SIGNED_IN_PAGE),
        SpaRoute("/search", SIGNED_IN_PAGE),
        SpaRoute("/courses", SIGNED_IN_PAGE),
        SpaRoute("/runs/:id", SIGNED_IN_PAGE),
        SpaRoute("/profile", SIGNED_IN_PAGE),
        SpaRoute("/account", SIGNED_IN_PAGE),
        SpaRoute("/account/*", SIGNED_IN_PAGE),
        SpaRoute("/account/mfa/disable", SIGNED_IN_PAGE),
        SpaRoute("/account/recovery-codes", SIGNED_IN_PAGE),
        SpaRoute("/account/sessions", SIGNED_IN_PAGE),
        SpaRoute("/billing", SIGNED_IN_PAGE),
        SpaRoute("/billing/return", SIGNED_IN_PAGE),
        SpaRoute("/my-courses", SIGNED_IN_PAGE),
        SpaRoute("/settings/privacy", SIGNED_IN_PAGE),
        # Entitlement-scoped pages.
        SpaRoute("/courses/:slug", COURSE_PAGE),
        SpaRoute("/courses/:slug/lessons/:lessonId", COURSE_PAGE),
        SpaRoute("/courses/:slug/capstone", COURSE_PAGE),
        SpaRoute("/courses/new", PROGRAM_BUILDER_PAGE),
        # Voice studio and course editing.
        SpaRoute("/consent", STUDIO_PAGE),
        SpaRoute("/enroll", STUDIO_PAGE),
        SpaRoute("/enroll/upload", STUDIO_PAGE),
        SpaRoute("/enroll/microphone", STUDIO_PAGE),
        SpaRoute("/profiles", STUDIO_PAGE),
        SpaRoute("/profiles/:id", STUDIO_PAGE),
        SpaRoute("/profiles/:id/verify", STUDIO_PAGE),
        SpaRoute("/programs/edit", STUDIO_PAGE),
        SpaRoute("/courses/:slug/edit", STUDIO_PAGE),
        # Admin_Console.
        SpaRoute("/admin/users", ADMIN_PAGE),
        SpaRoute("/admin/*", ADMIN_PAGE),
        # Org Branding_Editor, outside /admin/* so one Sidebar item is active (decision o).
        SpaRoute("/organisation/branding", ADMIN_PAGE),
    ]
)


class InvalidRouteError(ValueError):
    """The ``route`` parameter is not a same-origin dashboard path."""


def normalise_route(raw: str) -> str:
    """Path part of ``raw`` (query and fragment dropped, trailing slash removed).

    Raises :class:`InvalidRouteError` unless it is an absolute same-origin path
    made of unreserved characters, with no empty, ``.`` or ``..`` segments.
    """
    path = raw.split("#", 1)[0].split("?", 1)[0]
    if not path.startswith("/") or path.startswith("//"):
        raise InvalidRouteError("route must be an absolute path")
    parts = path[1:].split("/")
    if parts[-1] == "":
        parts = parts[:-1]  # trailing slash (and the root "/")
    for part in parts:
        if not _SEGMENT.fullmatch(part) or part in {".", ".."}:
            raise InvalidRouteError("invalid route segment")
    return "/" + "/".join(parts)


def resolve_route(path: str, table: Iterable[SpaRoute] = SPA_ROUTES) -> tuple[SpaRoute, dict[str, str]] | None:
    """Most specific route matching the normalised ``path`` and its parameters, or ``None``."""
    parts = tuple(p for p in path.split("/") if p)
    best: tuple[SpaRoute, dict[str, str]] | None = None
    for route in table:
        params = route.match(parts)
        if params is not None and (best is None or route.specificity > best[0].specificity):
            best = (route, params)
    return best


# ------------------------------------------------------------------ decision


@dataclass(frozen=True)
class AccessCheck:
    """Answer of the check endpoint. Never contains protected content."""

    allow: bool
    reason: str | None = None
    redirect: str | None = None

    def body(self) -> dict[str, Any]:
        if self.allow:
            return {"allow": True}
        return {"allow": False, "reason": self.reason, "redirect": self.redirect}


ALLOWED = AccessCheck(allow=True)


def pricing_redirect(plan_ref: str | None) -> str:
    """``/pricing?plan=<plan id>``, or ``/pricing`` when no Plan is known (Req 7.5)."""
    return f"{PRICING_PATH}?plan={quote(plan_ref, safe='')}" if plan_ref else PRICING_PATH


def redirect_for(deny: Deny) -> str | None:
    """SPA redirect target for a refusal, or ``None`` when the SPA shows a refusal page."""
    if deny.code == PAYMENT_REQUIRED:
        return pricing_redirect(deny.plan_ref)
    return REDIRECTS.get(deny.code)


def _refused(deny: Deny) -> AccessCheck:
    return AccessCheck(allow=False, reason=deny.code, redirect=redirect_for(deny))


def _final_inputs(spec: Policy, required: Any, now: datetime) -> tuple[Policy, ResourceFacts] | None:
    """Policy and facts for the full decision; ``None`` means the resource does not exist."""
    if required is None:
        return None
    if isinstance(required, OwnedCourse):
        if not required.owner_id:
            return None
        # Owner-only, no Entitlement: decide() step 8 (Admins may open other users' courses).
        return replace(spec, entitlement=None, owner=spec.entitlement), ResourceFacts(
            now=now, owner_id=str(required.owner_id)
        )
    if isinstance(required, RequiredScope):
        return spec, ResourceFacts(
            now=now, scope=required.scope, is_preview=required.is_preview, plan_ref=required.plan_ref
        )
    if isinstance(required, Scope):
        return spec, ResourceFacts(now=now, scope=required)
    logger.error("SPA requirement returned %s; refusing", type(required).__name__)
    return spec, ResourceFacts(now=now)  # no scope under an Entitlement policy: decide() refuses


def check_route(subject: Subject, path: str, catalogue: AccessCatalogue, now: datetime) -> AccessCheck:
    """Decide whether ``subject`` may open the normalised dashboard ``path``.

    Catalogue errors other than ``LookupError`` / ``ValueError`` propagate (the
    endpoint answers 503).
    """
    resolved = resolve_route(path)
    spec, params = (DENY_ALL, {}) if resolved is None else (resolved[0].policy, resolved[1])

    # Steps 1-7 first, without any catalogue lookup.
    pre = decide(subject, replace(spec, entitlement=None, owner=None), ResourceFacts(now=now))
    if isinstance(pre, Deny):
        return _refused(pre)
    requirement = spec.entitlement
    if spec.public or requirement is None:
        return ALLOWED

    try:
        required = requirement(params, catalogue)
    except (LookupError, ValueError):
        required = None
    inputs = _final_inputs(spec, required, now)
    if inputs is None:
        return _refused(Deny(404, NOT_FOUND))
    decision = decide(subject, *inputs)
    return _refused(decision) if isinstance(decision, Deny) else ALLOWED


# ------------------------------------------------------------------ endpoint

CHECK_POLICY = PUBLIC  # anyone may ask; the answer reveals only the caller's own access
_NO_STORE = {"Cache-Control": "no-store"}
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
ACCESS_UNAVAILABLE_MESSAGE = "Access checks are temporarily unavailable."


def _correlation_id(request: Request) -> str:
    """Return the edge-assigned request id, or a fresh opaque id in isolated apps."""
    request_id = getattr(getattr(request, "state", None), "request_id", None)
    if isinstance(request_id, str) and _SAFE_REQUEST_ID.fullmatch(request_id):
        return request_id
    return uuid.uuid4().hex


def _json(status_code: int, body: dict[str, Any]) -> JSONResponse:
    return JSONResponse(body, status_code=status_code, headers=dict(_NO_STORE))


@router.get("/check")
async def check_access(
    route: Annotated[str, Query(min_length=1, max_length=MAX_ROUTE_CHARS)],
    request: Request,
    subject: Subject = Depends(require(CHECK_POLICY)),
    catalogue: AccessCatalogue = Depends(get_access_catalogue),
    gate: Gate | None = Depends(get_gate),
) -> JSONResponse:
    try:
        path = normalise_route(route)
    except InvalidRouteError:
        return _json(422, {"error": INVALID_ROUTE})
    request_id = _correlation_id(request)
    try:
        now = gate.clock() if gate is not None else datetime.now(UTC)
        result = await run_in_threadpool(check_route, subject, path, catalogue, now)
    except Exception as exc:  # noqa: BLE001 - fail closed without revealing anything
        logger.error("access check failed request_id=%s (%s); refusing", request_id, type(exc).__name__)
        return _json(
            503,
            {
                "error": SERVICE_UNAVAILABLE,
                "message": ACCESS_UNAVAILABLE_MESSAGE,
                "request_id": request_id,
            },
        )
    return _json(200, result.body())


__all__ = [
    "ADMIN_PAGE",
    "CHECK_POLICY",
    "COURSE_PAGE",
    "COURSE_VIEW",
    "DENY_ALL",
    "INVALID_ROUTE",
    "MFA_ENROL_PAGE",
    "PROGRAM_BUILDER_PAGE",
    "PUBLIC_PAGE",
    "REDIRECTS",
    "SIGNED_IN_PAGE",
    "SPA_ROUTES",
    "STUDIO_PAGE",
    "TERMS_ACCEPT_PAGE",
    "VERIFY_PENDING_PAGE",
    "AccessCatalogue",
    "AccessCheck",
    "DefaultCatalogue",
    "InvalidRouteError",
    "OwnedCourse",
    "SpaRoute",
    "build_route_table",
    "check_route",
    "course_requirement",
    "get_access_catalogue",
    "normalise_route",
    "pricing_redirect",
    "program_builder_requirement",
    "redirect_for",
    "resolve_route",
    "router",
]
