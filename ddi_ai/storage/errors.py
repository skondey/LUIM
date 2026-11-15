"""Repository errors.

Domain validation failures are not wrapped: they surface as
``pydantic.ValidationError`` (a ``ValueError`` subclass).
"""

from __future__ import annotations


class RepositoryError(Exception):
    """Base class for repository errors."""


class NotFoundError(RepositoryError, LookupError):
    """The requested row does not exist."""


class ConflictError(RepositoryError):
    """A uniqueness constraint was violated (e.g. duplicate course slug)."""


class BudgetExceededError(RepositoryError):
    """Adding a cost would push a run past its ``cost_cap_usd``."""
