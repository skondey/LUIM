"""Access policies shared by the API routers (paid-access task 7.17; Req 7.8, 7.9, 12.1).

Every route declares exactly one :class:`~luim.access.model.Policy`
(default-deny, design decision 3). The routers use these through
``Depends(require_user(P))`` (:func:`luim.api.deps.require_user`), which
declares the policy for the registry and enforces it with the Access_Gate.

* :data:`SIGNED_IN` - any role, verified email, no Entitlement (runs: objects
  are owner-filtered in the route).
* :data:`COURSE_CREATION` - customized-course creation for every verified,
  account-eligible role. It has no Entitlement resolver; billing, credits, caps,
  ownership, and account-state checks remain enforced by the relevant routes.
* :data:`STUDIO` - voice studio, course listing and course editing:
  Authors and Admins by role (Req 7.9).
* :data:`ADMIN_ONLY` - every Admin_Console route; Learners and Authors get 403.

Route-specific policies with resolvers (course Entitlements) live next to
their routes, e.g. :data:`luim.api.routers.courses.COURSE_CONTENT`.
"""

from __future__ import annotations

from luim.access.model import ADMIN, ALL_ROLES, AUTHOR, Policy

SIGNED_IN = Policy()
# Customized-course creation is available to every verified, otherwise eligible
# role. The explicit capability is narrower than ``production`` and has no
# Entitlement resolver, so it cannot weaken entitlement-backed course viewing.
COURSE_CREATION = Policy(roles=ALL_ROLES, production=True, verified_course_creation=True)
STUDIO = Policy(roles=frozenset({AUTHOR, ADMIN}), production=True)
# Admin_Console routes (``api/routers/admin.py``, Req 13.6): Admins only, role from the DB row.
ADMIN_ONLY = Policy(roles=frozenset({ADMIN}))

__all__ = ["ADMIN_ONLY", "COURSE_CREATION", "SIGNED_IN", "STUDIO"]
