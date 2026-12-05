"""Pure access decision (design: Access_Gate evaluation order).

``decide(subject, policy, facts)`` has no side effects and does no I/O. The
first matching step wins:

 1. Public route: allow.
 2. No authenticated subject: 401.
 3. No role (migration-orphaned, Req 12.7) or deletion pending (Req 21.8): 403.
 4. MFA enrolment pending (Req 17.3, 17.9): 403 unless the route allows it.
 5. Email unverified (Req 6.3): 403 unless the route allows it.
 6. Terms re-acceptance pending (Req 22.7): 403 unless the route allows it.
 7. Role not in ``policy.roles`` (Req 12.1, 12.3, 13.6): 403, audited.
 8. Owned resource missing, or owned by someone else (Req 12.2): 404 with one
    body for both cases. Admins may reach other users' objects (Req 12.1).
 9. Verified customized-course creation: allow when the explicit policy
    capability is set without an Entitlement resolver.
10. Role bypass (Req 7.9): Admin for everything, Author for production routes.
11. Preview_Lesson (Req 7.10): allow.
12. Entitlement (Req 7.2, 7.3, 7.12): allow if an Entitlement active at
    ``facts.now`` covers the required scope, else 402 with the Plan ref (Req 7.4).
"""

from __future__ import annotations

from luim.access.model import (
    ADMIN,
    AUTHOR,
    Allow,
    Decision,
    Deny,
    Policy,
    ResourceFacts,
    Subject,
)

AUTHENTICATION_REQUIRED = "authentication_required"
ROLE_UNASSIGNED = "role_unassigned"
DELETION_PENDING = "account_deletion_pending"
MFA_ENROLMENT_REQUIRED = "mfa_enrolment_required"
EMAIL_VERIFICATION_REQUIRED = "email_verification_required"
TERMS_ACCEPTANCE_REQUIRED = "terms_acceptance_required"
FORBIDDEN = "forbidden"
NOT_FOUND = "not_found"
PAYMENT_REQUIRED = "payment_required"


def decide(subject: Subject | None, policy: Policy, facts: ResourceFacts) -> Decision:
    """Return :class:`Allow` or :class:`Deny` for one request. Pure."""
    # 1. Public routes.
    if policy.public:
        return Allow("public")

    # 2. Authentication.
    if subject is None or subject.user_id is None:
        return Deny(401, AUTHENTICATION_REQUIRED)

    # 3. Orphaned role or deletion pending: nothing beyond public pages.
    if subject.role is None:
        return Deny(403, ROLE_UNASSIGNED)
    if subject.deletion_pending:
        return Deny(403, DELETION_PENDING)

    # 4-6. Account-state preconditions, each waivable per route.
    if subject.mfa_pending and not policy.allow_mfa_pending:
        return Deny(403, MFA_ENROLMENT_REQUIRED)
    if not subject.email_verified and not policy.allow_unverified:
        return Deny(403, EMAIL_VERIFICATION_REQUIRED)
    if subject.needs_terms and not policy.allow_terms_pending:
        return Deny(403, TERMS_ACCEPTANCE_REQUIRED)

    # 7. Role allowlist (refusal is audited by the middleware).
    if subject.role not in policy.roles:
        return Deny(403, FORBIDDEN, audit=True)

    # 8. Ownership: missing and foreign objects get the identical 404.
    if policy.owner is not None:
        if not facts.exists or facts.owner_id is None:
            return Deny(404, NOT_FOUND)
        if facts.owner_id != subject.user_id and subject.role != ADMIN:
            return Deny(404, NOT_FOUND)

    # 9. Verified customized-course creation is an explicit policy capability.
    # It must not be combined with an Entitlement resolver: entitlement-backed
    # routes remain subject to the checks below, including the Admin safeguards.
    if policy.verified_course_creation and policy.entitlement is None:
        return Allow("verified_course_creation")

    # 10. Role bypass instead of Entitlement.
    if subject.role == ADMIN:
        return Allow("role_bypass")
    if subject.role == AUTHOR and policy.production:
        return Allow("role_bypass")

    # 11. Preview_Lesson.
    if facts.is_preview:
        return Allow("preview")

    # 11. Entitlement, checked against its validity window at decision time.
    required = facts.scope
    if required is None:
        if policy.entitlement is not None:
            # The route needs an Entitlement but no scope was resolved: fail closed.
            return Deny(403, FORBIDDEN)
        return Allow("no_entitlement_required")
    if any(e.grants(required, facts.now) for e in subject.entitlements):
        return Allow("entitlement")
    return Deny(402, PAYMENT_REQUIRED, plan_ref=facts.plan_ref)
