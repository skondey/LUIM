"""Access_Gate value objects (design: ``luim/access/``).

Pure data only: no database, FastAPI or Redis imports, so ``decide()`` can be
property-tested in isolation. The FastAPI layer (``gate.py``) gathers these
inputs from the access token, the user row and the route's resolvers.

Stored role names stay ``student`` / ``lecturer`` / ``admin``; the Glossary maps
them to Learner / Author / Admin (design decision 1).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Literal, get_args

Role = Literal["student", "lecturer", "admin"]
LEARNER: Role = "student"
AUTHOR: Role = "lecturer"
ADMIN: Role = "admin"
ALL_ROLES: frozenset[Role] = frozenset(get_args(Role))

ScopeKind = Literal["course", "all_catalogue", "program_builder"]
SCOPE_KINDS: frozenset[str] = frozenset(get_args(ScopeKind))

EntitlementStatus = Literal["active", "expired", "revoked"]
DenyStatus = Literal[401, 402, 403, 404]


@dataclass(frozen=True)
class Scope:
    """What an Entitlement grants, or what a route requires.

    ``course`` scopes name one catalogue course in ``ref``; ``all_catalogue`` and
    ``program_builder`` carry no ``ref`` (mirrors ``entitlements.scope_kind/scope_ref``).
    """

    kind: ScopeKind
    ref: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in SCOPE_KINDS:
            raise ValueError(f"unknown scope kind: {self.kind!r}")
        if self.kind == "course":
            if not self.ref:
                raise ValueError("course scope requires a course ref")
        elif self.ref is not None:
            raise ValueError(f"{self.kind} scope takes no ref")

    @classmethod
    def course(cls, ref: str) -> Scope:
        return cls("course", ref)

    @classmethod
    def all_catalogue(cls) -> Scope:
        return cls("all_catalogue")

    @classmethod
    def program_builder(cls) -> Scope:
        return cls("program_builder")

    def covers(self, required: Scope) -> bool:
        """True if an Entitlement with this scope covers ``required`` (Req 7.2, 7.3)."""
        if self == required:
            return True
        return self.kind == "all_catalogue" and required.kind == "course"


@dataclass(frozen=True)
class Entitlement:
    """An Entitlement as seen by the Gate: scope, status and validity window.

    The window is half-open ``[valid_from, valid_until)``; ``valid_until=None``
    means open-ended. Datetimes are expected to be timezone-aware UTC.
    """

    scope: Scope
    status: EntitlementStatus = "active"
    valid_from: datetime | None = None
    valid_until: datetime | None = None

    def is_active(self, now: datetime) -> bool:
        """Active means status ``active`` and ``now`` inside the window (Req 7.2, 7.12)."""
        if self.status != "active":
            return False
        if self.valid_from is not None and now < self.valid_from:
            return False
        if self.valid_until is not None and now >= self.valid_until:
            return False
        return True

    def grants(self, required: Scope, now: datetime) -> bool:
        return self.is_active(now) and self.scope.covers(required)


@dataclass(frozen=True)
class Subject:
    """The caller, built server-side on every request (role from the DB row, Req 12.1).

    ``user_id=None`` means unauthenticated. ``role=None`` means migration-orphaned
    (Req 12.7).
    """

    user_id: str | None = None
    role: Role | None = None
    email_verified: bool = False
    needs_terms: bool = False
    mfa_pending: bool = False
    entitlements: frozenset[Entitlement] = frozenset()
    deletion_pending: bool = False

    @property
    def authenticated(self) -> bool:
        return self.user_id is not None


ANONYMOUS = Subject()


@dataclass(frozen=True)
class Policy:
    """Per-route access policy (Req 7.8: every route must declare one).

    ``entitlement`` and ``owner`` are resolvers the gate calls to fill
    :class:`ResourceFacts`; ``decide()`` only checks whether they are set and
    never calls them. ``production`` marks voice studio, course production and
    course editing functions, which Authors reach by role (Req 7.9).
    ``verified_course_creation`` marks a customized-course creation policy that
    any verified, otherwise eligible role may use. It is intentionally separate
    from ``production`` so learner access is not widened for studio editing or
    entitlement-backed course viewing.
    """

    public: bool = False
    roles: frozenset[Role] = ALL_ROLES
    entitlement: Callable[..., Any] | None = field(default=None, compare=False)
    owner: Callable[..., Any] | None = field(default=None, compare=False)
    production: bool = False
    verified_course_creation: bool = False
    allow_unverified: bool = False
    allow_terms_pending: bool = False
    allow_mfa_pending: bool = False


@dataclass(frozen=True)
class ResourceFacts:
    """Resolved facts about the requested resource, gathered by the gate.

    - ``now``: decision time; Entitlement windows are checked against it.
    - ``scope``: required Entitlement scope (from ``policy.entitlement``), if any.
    - ``exists`` / ``owner_id``: ownership facts (from ``policy.owner``).
    - ``is_preview``: the resource is a Preview_Lesson (or its captions).
    - ``plan_ref``: id of the Plan that would grant ``scope``, for 402 responses.
    """

    now: datetime
    scope: Scope | None = None
    exists: bool = True
    owner_id: str | None = None
    is_preview: bool = False
    plan_ref: str | None = None


@dataclass(frozen=True)
class Allow:
    """Request may proceed. ``reason`` is informational (logs and tests)."""

    reason: str = "allowed"

    @property
    def allowed(self) -> bool:
        return True


@dataclass(frozen=True)
class Deny:
    """Request refused. The body never contains protected content (Req 7.4).

    ``audit`` is set for role refusals so the middleware records them (Req 12.3, 13.6).
    """

    status: DenyStatus
    code: str
    plan_ref: str | None = None
    audit: bool = False

    @property
    def allowed(self) -> bool:
        return False

    def body(self) -> dict[str, Any]:
        if self.status == 402:
            return {"error": self.code, "plan": self.plan_ref}
        return {"error": self.code}


Decision = Allow | Deny
