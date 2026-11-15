"""Helpers shared by the async repositories."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, TypeVar

from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ddi_ai.storage.errors import ConflictError

UNIQUE_VIOLATION = "23505"  # Postgres SQLSTATE

M = TypeVar("M", bound=BaseModel)


def revalidate(model: M, **changes: Any) -> M:
    """Return a copy of ``model`` with ``changes`` applied, re-running all validators.

    ``model_copy(update=...)`` skips validation, so this is used for every
    state change that must respect the domain rules.
    """
    return type(model).model_validate({**model.model_dump(), **changes})


@asynccontextmanager
async def guarded_write(session: AsyncSession, conflict_message: str) -> AsyncIterator[None]:
    """Run ORM changes in a SAVEPOINT and flush them.

    A unique violation becomes :class:`ConflictError`. Only the savepoint is
    rolled back, so the caller's outer transaction stays usable.

    Make the ORM changes *inside* the block: ``begin_nested`` flushes any
    pending state before the SAVEPOINT is created.
    """
    try:
        async with session.begin_nested():
            yield
            await session.flush()
    except IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) == UNIQUE_VIOLATION:
            raise ConflictError(conflict_message) from exc
        raise
