"""Access policies shared by the API routers (paid-access task 7.17; Req 7.8, 7.9, 12.1).

Every route declares exactly one :class:`~ddi_ai.access.model.Policy`
(default-deny, design decision 3). The routers use these through
``Depends(require_user(P))`` (:func:`ddi_ai.api.deps.require_user`), which
declares the policy for the registry and enforces it with the Access_Gate.

* :data:`SIGNED_IN` - any role, verified email, no Entitlement (runs: objects
  are owner-filtered in the route).
* :data:`STUDIO` - voice studio, course production and course editing:
  Authors and Admins by role (Req 7.9). Learners get 403 (audited).
* :data:`ADMIN_ONLY` - every Admin_Console route; Learners and Authors get 403.

Route-specific policies with resolvers (course Entitlements) live next to
their routes, e.g. :data:`ddi_ai.api.routers.courses.COURSE_CONTENT`.
"""

from __future__ import annotations

from ddi_ai.access.model import ADMIN, AUTHOR, Policy

SIGNED_IN = Policy()
STUDIO = Policy(roles=frozenset({AUTHOR, ADMIN}), production=True)
# Admin_Console routes (``api/routers/admin.py``, Req 13.6): Admins only, role from the DB row.
ADMIN_ONLY = Policy(roles=frozenset({ADMIN}))

__all__ = ["ADMIN_ONLY", "SIGNED_IN", "STUDIO"]
