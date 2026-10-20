"""Access_Gate pure decision (task 6.1): example tests for the 11-step order."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from ddi_ai.access import (
    ADMIN,
    AUTHOR,
    LEARNER,
    Allow,
    Deny,
    Entitlement,
    Policy,
    ResourceFacts,
    Scope,
    Subject,
    decide,
)

NOW = datetime(2025, 6, 1, 12, 0, tzinfo=timezone.utc)
COURSE = Scope.course("docker")
OTHER_COURSE = Scope.course("kubernetes")


def _resolver(*_args, **_kwargs):  # stands in for a route's scope/owner resolver
    return None


def subject(role=LEARNER, **kw) -> Subject:
    base = dict(user_id="u1", role=role, email_verified=True)
    base.update(kw)
    return Subject(**base)


def facts(**kw) -> ResourceFacts:
    return ResourceFacts(now=NOW, **kw)


def ent(scope: Scope, status="active", start=NOW - timedelta(days=1), end=None) -> Entitlement:
    return Entitlement(scope=scope, status=status, valid_from=start, valid_until=end)


COURSE_POLICY = Policy(entitlement=_resolver)
COURSE_FACTS = facts(scope=COURSE, plan_ref="course-docker")


# --- steps 1-2: public and authentication -------------------------------------------------


def test_public_route_allows_anyone():
    assert decide(None, Policy(public=True), facts()) == Allow("public")
    orphan = subject(role=None, deletion_pending=True, email_verified=False)
    assert decide(orphan, Policy(public=True), facts()).allowed


@pytest.mark.parametrize("subj", [None, Subject()])
def test_unauthenticated_gets_401(subj):
    d = decide(subj, COURSE_POLICY, COURSE_FACTS)
    assert isinstance(d, Deny) and d.status == 401 and d.code == "authentication_required"


# --- steps 3-6: account state -------------------------------------------------------------


def test_orphaned_role_denied_even_with_entitlement():
    s = subject(role=None, entitlements=frozenset({ent(COURSE)}))
    d = decide(s, COURSE_POLICY, COURSE_FACTS)
    assert (d.status, d.code) == (403, "role_unassigned")


def test_deletion_pending_denies_every_entitlement_and_admin():
    for role in (LEARNER, ADMIN):
        s = subject(role=role, deletion_pending=True, entitlements=frozenset({ent(COURSE)}))
        d = decide(s, COURSE_POLICY, COURSE_FACTS)
        assert (d.status, d.code) == (403, "account_deletion_pending")


def test_mfa_pending_only_allows_enrolment_routes():
    s = subject(role=AUTHOR, mfa_pending=True)
    d = decide(s, Policy(production=True), facts())
    assert (d.status, d.code) == (403, "mfa_enrolment_required")
    assert decide(s, Policy(allow_mfa_pending=True), facts()).allowed


def test_unverified_email_blocked_except_allowed_routes():
    s = subject(email_verified=False, entitlements=frozenset({ent(COURSE)}))
    d = decide(s, COURSE_POLICY, COURSE_FACTS)
    assert (d.status, d.code) == (403, "email_verification_required")
    assert decide(s, Policy(allow_unverified=True), facts()).allowed


def test_terms_pending_blocks_until_accepted():
    s = subject(role=ADMIN, needs_terms=True)
    d = decide(s, Policy(), facts())
    assert (d.status, d.code) == (403, "terms_acceptance_required")
    assert decide(s, Policy(allow_terms_pending=True), facts()).allowed


def test_mfa_checked_before_email_and_terms():
    s = subject(mfa_pending=True, email_verified=False, needs_terms=True)
    assert decide(s, Policy(), facts()).code == "mfa_enrolment_required"
    s2 = replace(s, mfa_pending=False)
    assert decide(s2, Policy(), facts()).code == "email_verification_required"


# --- step 7: roles ------------------------------------------------------------------------


def test_role_not_permitted_is_403_and_audited():
    admin_only = Policy(roles=frozenset({ADMIN}))
    for role in (LEARNER, AUTHOR):
        d = decide(subject(role=role), admin_only, facts())
        assert d == Deny(403, "forbidden", audit=True)
    assert decide(subject(role=ADMIN), admin_only, facts()).allowed


def test_learner_cannot_open_voice_studio():
    studio = Policy(roles=frozenset({AUTHOR, ADMIN}), production=True)
    assert decide(subject(role=LEARNER), studio, facts()).status == 403
    assert decide(subject(role=AUTHOR), studio, facts()).allowed


# --- step 8: ownership --------------------------------------------------------------------


def test_foreign_and_missing_objects_get_identical_404():
    owned = Policy(owner=_resolver)
    foreign = decide(subject(), owned, facts(owner_id="u2"))
    missing = decide(subject(), owned, facts(exists=False))
    assert foreign == missing == Deny(404, "not_found")
    assert foreign.body() == missing.body() == {"error": "not_found"}
    assert decide(subject(), owned, facts(owner_id="u1")).allowed


def test_admin_reaches_other_users_objects_but_not_missing_ones():
    owned = Policy(owner=_resolver)
    assert decide(subject(role=ADMIN), owned, facts(owner_id="u2")).allowed
    assert decide(subject(role=ADMIN), owned, facts(exists=False)).status == 404


# --- steps 9-10: role bypass and preview --------------------------------------------------


def test_admin_bypasses_entitlement():
    assert decide(subject(role=ADMIN), COURSE_POLICY, COURSE_FACTS) == Allow("role_bypass")


def test_author_bypasses_only_for_production_routes():
    author = subject(role=AUTHOR)
    assert decide(author, COURSE_POLICY, COURSE_FACTS).status == 402
    editing = Policy(entitlement=_resolver, production=True)
    assert decide(author, editing, COURSE_FACTS) == Allow("role_bypass")


def test_preview_lesson_allows_verified_user_without_entitlement():
    preview = facts(scope=COURSE, is_preview=True, plan_ref="course-docker")
    assert decide(subject(), COURSE_POLICY, preview) == Allow("preview")
    unverified = subject(email_verified=False)
    assert decide(unverified, COURSE_POLICY, preview).status == 403


# --- step 11: Entitlements ----------------------------------------------------------------


def test_no_entitlement_returns_402_with_plan_ref_only():
    d = decide(subject(), COURSE_POLICY, COURSE_FACTS)
    assert d == Deny(402, "payment_required", plan_ref="course-docker")
    assert d.body() == {"error": "payment_required", "plan": "course-docker"}


def test_course_and_all_catalogue_entitlements_cover_course():
    for scope in (COURSE, Scope.all_catalogue()):
        s = subject(entitlements=frozenset({ent(scope)}))
        assert decide(s, COURSE_POLICY, COURSE_FACTS) == Allow("entitlement")


def test_other_scopes_do_not_cover():
    s = subject(entitlements=frozenset({ent(OTHER_COURSE), ent(Scope.program_builder())}))
    assert decide(s, COURSE_POLICY, COURSE_FACTS).status == 402
    s2 = subject(entitlements=frozenset({ent(Scope.all_catalogue())}))
    pb = facts(scope=Scope.program_builder(), plan_ref="builder")
    assert decide(s2, COURSE_POLICY, pb) == Deny(402, "payment_required", plan_ref="builder")


def test_program_builder_entitlement_allows_program_builder():
    s = subject(entitlements=frozenset({ent(Scope.program_builder())}))
    assert decide(s, COURSE_POLICY, facts(scope=Scope.program_builder())).allowed


@pytest.mark.parametrize("status", ["expired", "revoked"])
def test_inactive_status_denied(status):
    s = subject(entitlements=frozenset({ent(COURSE, status=status)}))
    assert decide(s, COURSE_POLICY, COURSE_FACTS).status == 402


def test_validity_window_checked_at_decision_time():
    end = NOW + timedelta(minutes=5)
    s = subject(entitlements=frozenset({ent(COURSE, start=NOW, end=end)}))
    assert decide(s, COURSE_POLICY, COURSE_FACTS).allowed  # starts exactly now
    before = replace(COURSE_FACTS, now=NOW - timedelta(seconds=1))
    assert decide(s, COURSE_POLICY, before).status == 402
    at_end = replace(COURSE_FACTS, now=end)
    assert decide(s, COURSE_POLICY, at_end).status == 402  # window is [start, end)
    just_before_end = replace(COURSE_FACTS, now=end - timedelta(microseconds=1))
    assert decide(s, COURSE_POLICY, just_before_end).allowed


def test_open_ended_entitlement_stays_active():
    s = subject(entitlements=frozenset({ent(COURSE, end=None)}))
    later = replace(COURSE_FACTS, now=NOW + timedelta(days=3650))
    assert decide(s, COURSE_POLICY, later).allowed


def test_route_without_entitlement_requirement_allows_permitted_role():
    assert decide(subject(), Policy(), facts()) == Allow("no_entitlement_required")


def test_unresolved_required_scope_fails_closed():
    d = decide(subject(entitlements=frozenset({ent(Scope.all_catalogue())})), COURSE_POLICY, facts())
    assert (d.status, d.code) == (403, "forbidden")


# --- model validation ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind, ref",
    [("course", None), ("course", ""), ("all_catalogue", "x"), ("program_builder", "x"), ("bogus", None)],
)
def test_invalid_scopes_rejected(kind, ref):
    with pytest.raises(ValueError):
        Scope(kind, ref)
