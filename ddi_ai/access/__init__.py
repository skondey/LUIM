"""Access_Gate: access model and the pure ``decide()`` function."""

from ddi_ai.access.decide import decide
from ddi_ai.access.model import (
    ADMIN,
    ALL_ROLES,
    ANONYMOUS,
    AUTHOR,
    LEARNER,
    Allow,
    Decision,
    Deny,
    Entitlement,
    Policy,
    ResourceFacts,
    Role,
    Scope,
    Subject,
)

__all__ = [
    "ADMIN",
    "ALL_ROLES",
    "ANONYMOUS",
    "AUTHOR",
    "LEARNER",
    "Allow",
    "Decision",
    "Deny",
    "Entitlement",
    "Policy",
    "ResourceFacts",
    "Role",
    "Scope",
    "Subject",
    "decide",
]
