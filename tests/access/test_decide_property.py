"""Property 40: Access decision matrix (task 6.2).

Generates arbitrary subjects (anonymous or not, any role or none, verification, MFA,
terms and deletion state, Entitlements with any status and validity window), arbitrary
route policies and decision times, and checks ``decide`` against an independent
reference model of the design's decision matrix.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from hypothesis import event, given, settings
from hypothesis import strategies as st

from ddi_ai.access.decide import decide
from ddi_ai.access.model import (
    ADMIN,
    ALL_ROLES,
    AUTHOR,
    Allow,
    Deny,
    Entitlement,
    Policy,
    ResourceFacts,
    Scope,
    Subject,
)

BASE = datetime(2025, 6, 1, 12, 0, tzinfo=timezone.utc)
USERS = ("u1", "u2")
COURSES = ("docker", "kubernetes", "python")


def _resolver(*_args, **_kwargs):  # stands in for a route's scope/owner resolver
    return None


# --- strategies ---------------------------------------------------------------------------

# Biased booleans so a meaningful share of cases reaches the Entitlement step.
rarely = st.integers(0, 3).map(lambda n: n == 0)
mostly = rarely.map(lambda b: not b)

# Times on a small minute grid so decision times often land exactly on window bounds.
times = st.integers(-10, 10).map(lambda m: BASE + timedelta(minutes=m))

scopes = st.one_of(
    st.sampled_from(COURSES).map(Scope.course),
    st.just(Scope.all_catalogue()),
    st.just(Scope.program_builder()),
)


@st.composite
def entitlements(draw) -> Entitlement:
    start = draw(st.none() | times)
    end = draw(st.none() | times)
    if start is not None and end is not None and end < start:
        start, end = end, start
    return Entitlement(
        scope=draw(scopes),
        status=draw(st.sampled_from(["active", "active", "expired", "revoked"])),
        valid_from=start,
        valid_until=end,
    )


@st.composite
def subjects(draw) -> Subject | None:
    if draw(rarely):
        return None
    return Subject(
        user_id=draw(st.none() | st.sampled_from(USERS)) if draw(rarely) else "u1",
        role=None if draw(rarely) else draw(st.sampled_from(sorted(ALL_ROLES))),
        email_verified=draw(mostly),
        needs_terms=draw(rarely),
        mfa_pending=draw(rarely),
        entitlements=draw(st.frozensets(entitlements(), max_size=4)),
        deletion_pending=draw(rarely),
    )


@st.composite
def policies(draw) -> Policy:
    return Policy(
        public=draw(rarely),
        roles=draw(st.just(ALL_ROLES) | st.frozensets(st.sampled_from(sorted(ALL_ROLES)))),
        entitlement=_resolver if draw(st.booleans()) else None,
        owner=_resolver if draw(rarely) else None,
        production=draw(st.booleans()),
        allow_unverified=draw(rarely),
        allow_terms_pending=draw(rarely),
        allow_mfa_pending=draw(rarely),
    )


@st.composite
def facts_for(draw, policy: Policy) -> ResourceFacts:
    # The gate only resolves a scope (and its Plan) when the route declares a resolver;
    # a declared resolver may still fail to resolve one (the fail-closed case).
    scope = draw(st.none() | scopes) if policy.entitlement is not None else None
    plan_ref = None
    if scope is not None:
        plan_ref = f"plan-{scope.kind}-{scope.ref}" if scope.ref else f"plan-{scope.kind}"
    return ResourceFacts(
        now=draw(times),
        scope=scope,
        exists=draw(mostly),
        owner_id=draw(st.none() | st.sampled_from(USERS)),
        is_preview=draw(rarely),
        plan_ref=plan_ref,
    )


@st.composite
def cases(draw):
    policy = draw(policies())
    return draw(subjects()), policy, draw(facts_for(policy))


# --- reference model ----------------------------------------------------------------------


def _active_at(e: Entitlement, now: datetime) -> bool:
    """Status ``active`` and ``now`` inside the half-open window (Req 7.2, 7.12)."""
    return (
        e.status == "active"
        and (e.valid_from is None or e.valid_from <= now)
        and (e.valid_until is None or now < e.valid_until)
    )


def _covers(granted: Scope, required: Scope) -> bool:
    """Same scope, or All_Catalogue covering a single course (Req 7.2, 7.3)."""
    return granted == required or (granted.kind == "all_catalogue" and required.kind == "course")


def expected_outcome(subject: Subject | None, policy: Policy, facts: ResourceFacts) -> str:
    """Category of the expected decision under the design's access matrix."""
    if policy.public:
        return "allow"
    if subject is None or subject.user_id is None:
        return "unauthenticated_401"
    account_ok = (
        subject.role is not None  # Req 12.7 orphaned role
        and not subject.deletion_pending  # Req 21.8
        and (not subject.mfa_pending or policy.allow_mfa_pending)  # Req 17.3
        and (subject.email_verified or policy.allow_unverified)  # Req 6.3
        and (not subject.needs_terms or policy.allow_terms_pending)  # Req 22.7
    )
    if not account_ok:
        return "account_403"
    if subject.role not in policy.roles:  # Req 12.1, 12.3, 13.6
        return "role_403"
    if policy.owner is not None:
        visible = (
            facts.exists
            and facts.owner_id is not None
            and (facts.owner_id == subject.user_id or subject.role == ADMIN)
        )
        if not visible:
            return "not_found_404"
    if subject.role == ADMIN or (subject.role == AUTHOR and policy.production):  # Req 7.9
        return "allow"
    if facts.is_preview:  # Req 7.10
        return "allow"
    if facts.scope is None:
        return "allow" if policy.entitlement is None else "unresolved_403"
    if any(_active_at(e, facts.now) and _covers(e.scope, facts.scope) for e in subject.entitlements):
        return "allow"
    return "payment_402"  # Req 7.4


STATUS = {
    "unauthenticated_401": 401,
    "account_403": 403,
    "role_403": 403,
    "not_found_404": 404,
    "unresolved_403": 403,
    "payment_402": 402,
}


# --- property -----------------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 40: Access decision matrix
@settings(max_examples=300)
@given(cases())
def test_access_decision_matrix(case):
    """**Validates: Requirements 6.3, 7.2, 7.3, 7.4, 7.9, 7.10, 7.12, 12.1, 12.3, 13.6, 17.3, 21.8, 22.7**"""
    subject, policy, facts = case
    outcome = expected_outcome(subject, policy, facts)
    event(outcome)

    decision = decide(subject, policy, facts)

    # Allow exactly when role, account state and bypass/preview/active Entitlement hold.
    assert decision.allowed == (outcome == "allow"), (outcome, decision)
    if outcome == "allow":
        assert isinstance(decision, Allow)
        return

    assert isinstance(decision, Deny)
    assert decision.status == STATUS[outcome], (outcome, decision)
    # Only role refusals are audited (Req 12.3, 13.6).
    assert decision.audit == (outcome == "role_403"), (outcome, decision)

    body = decision.body()
    if outcome == "payment_402":
        # 402 carries the Plan reference and nothing else: no protected content (Req 7.4).
        assert decision.plan_ref is not None and decision.plan_ref == facts.plan_ref
        assert body == {"error": "payment_required", "plan": facts.plan_ref}

        # Only the Entitlement is missing: an active covering one turns it into Allow,
        # while inactive or out-of-window ones do not (Req 7.2, 7.12).
        assert subject is not None
        granted = replace(
            subject, entitlements=subject.entitlements | {Entitlement(scope=facts.scope)}
        )
        assert decide(granted, policy, facts) == Allow("entitlement")
        stale = replace(
            subject,
            entitlements=subject.entitlements
            | {
                Entitlement(scope=facts.scope, status="revoked"),
                Entitlement(scope=facts.scope, status="expired"),
                Entitlement(scope=facts.scope, valid_until=facts.now),
                Entitlement(scope=facts.scope, valid_from=facts.now + timedelta(seconds=1)),
            },
        )
        assert decide(stale, policy, facts) == decision
    else:
        assert body == {"error": decision.code}
        assert decision.plan_ref is None
