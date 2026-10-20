"""Role migration for existing accounts (Req 12.6, 12.7; migration 0005).

Stored role names stay ``student`` / ``lecturer`` / ``admin``; the Glossary maps
them onto Learner / Author / Admin. So for valid rows the migration is a
value-preserving no-op. Any other stored value (including near-misses such as
``"Admin"`` or ``" admin"``) is cleared to ``None``: an account with no role can
reach Public_Pages only until an Admin assigns one. Matching is exact on
purpose, so a malformed value can never be promoted to a privileged role.

Pure: no database imports. Migration 0005 reads ``(id, role)`` rows, calls
:func:`migrate_roles`, writes back the rows whose role changed and prints the
orphaned ids.

Idempotent: ``migrate_roles(migrate_roles(rows)[0])`` returns the same rows and
no orphaned ids, because ``None`` is a fixed point (it is already "no role" and
is not reported again).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

__all__ = ["VALID_ROLES", "migrate_role", "migrate_roles"]

# Learner, Author, Admin (Glossary). Must match ``ddi_ai.db.tables.USER_ROLES``.
VALID_ROLES: frozenset[str] = frozenset({"student", "lecturer", "admin"})


def migrate_role(role: object) -> str | None:
    """Return the migrated value of one stored role: kept when valid, else ``None``."""
    return role if isinstance(role, str) and role in VALID_ROLES else None


def migrate_roles(
    rows: Iterable[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Migrate the ``role`` of each row; return ``(rows, orphaned_ids)``.

    Each input row must have ``id`` and ``role`` keys. Output rows are new dicts
    in input order with every other key (credentials, timestamps, ...) copied
    unchanged; only ``role`` may change. ``orphaned_ids`` lists ``str(id)`` of
    the rows whose non-null role was unknown and is now ``None``, in input order.
    Rows whose role is already ``None`` are left alone and not listed.
    """
    migrated: list[dict[str, Any]] = []
    orphaned: list[str] = []
    for row in rows:
        out = dict(row)
        current = out["role"]
        new = migrate_role(current)
        if current is not None and new is None:
            orphaned.append(str(out["id"]))
        out["role"] = new
        migrated.append(out)
    return migrated, orphaned
