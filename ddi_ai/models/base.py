"""Shared building blocks for the domain models.

* :class:`DomainModel` forbids unknown keys and adds ``to_json`` / ``from_json``.
  The round-trip contract is ``Model.from_json(m.to_json()) == m``.
* Datetimes are :class:`pydantic.AwareDatetime`; naive datetimes are rejected.
* Asset references are :data:`StorageKey`: relative POSIX keys validated with
  the same rules as the file-storage layer, so a model can never point outside
  the storage root.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from ddi_ai.storage.files import LocalFileStorage, StorageError


def utc_now() -> datetime:
    """Timezone-aware ``now`` in UTC (default factory for timestamps)."""
    return datetime.now(UTC)


def _storage_key(value: str) -> str:
    # Reuse the storage layer's normalizer so key rules cannot drift.
    try:
        return LocalFileStorage._normalize_key(value)
    except StorageError as exc:
        raise ValueError(str(exc)) from exc


StorageKey = Annotated[str, AfterValidator(_storage_key)]
"""Relative storage key such as ``courses/docker/s01e01/video.mp4``."""

NonEmptyStr = Annotated[str, Field(min_length=1)]

# Stable identifier used for outcomes, quiz questions, tasks, ...
Identifier = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._-]*$", max_length=64)]


def find_duplicates(values: list[str]) -> list[str]:
    """Return values that occur more than once, in first-seen order."""
    seen: set[str] = set()
    dupes: list[str] = []
    for v in values:
        if v in seen and v not in dupes:
            dupes.append(v)
        seen.add(v)
    return dupes


class DomainModel(BaseModel):
    """Base for all domain models: strict keys plus JSON helpers."""

    model_config = ConfigDict(extra="forbid", validate_default=True)

    def to_json(self, *, indent: int | None = 2) -> str:
        """Serialize to a JSON string (pretty-printed by default)."""
        return self.model_dump_json(indent=indent)

    @classmethod
    def from_json(cls, data: str | bytes) -> Self:
        """Parse and validate a JSON document produced by :meth:`to_json`."""
        return cls.model_validate_json(data)

    def to_dict(self) -> dict:
        """JSON-compatible dict (datetimes and decimals become strings)."""
        return self.model_dump(mode="json")

    @classmethod
    def from_dict(cls, data: dict) -> Self:
        return cls.model_validate(data)
