#!/usr/bin/env python3
"""PII_Inventory checker for CI (Req 15.1, 15.2, 15.6; task 25.3).

Checks ``docs/privacy/pii_inventory.yaml`` against the code:

* Every SQLAlchemy column (``ddi_ai.db.tables``, ``Base.metadata``) whose name
  matches :data:`PII_NAME_HEURISTICS` declares ``info={"pii": <category>}``, or
  ``info={"pii": None}`` once reviewed as not PII. Foreign-key ``*_id`` columns,
  numeric and date/time columns and :data:`HEURISTIC_ALLOWLIST` are skipped.
* Every declared PII column is listed as ``table.column`` under its category's
  ``locations``; every ``ddi_ai.security.egress`` client under each category it
  sends (``recipients``); every ``ddi_ai.security.locations`` storage location
  under each category it holds (``locations``).
* Every Glossary category (``ddi_ai.security.egress.PII_CATEGORIES``) has an
  entry, and no entry has an empty purpose, legal basis, locations, encryption,
  roles, retention period or ``retention_key``.

Each problem is printed on its own line naming the column, client, location or
category. Exit status 1 on any problem, 0 otherwise.

Usage: ``python scripts/check_pii_inventory.py [--root REPO_ROOT]``
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

import yaml
from sqlalchemy import Column, MetaData
from sqlalchemy.sql import sqltypes

DEFAULT_ROOT = Path(__file__).resolve().parents[1]
INVENTORY_RELPATH = Path("docs") / "privacy" / "pii_inventory.yaml"

# Name parts that suggest PII. Matched against whole ``_``-separated parts of the
# column name (plural ``s``/``es`` allowed), so ``ip`` matches ``source_ip`` but
# not ``description``.
PII_NAME_HEURISTICS: tuple[str, ...] = (
    "email",
    "phone",
    "name",
    "address",
    "ip",
    "token",
    "password",
    "secret",
    "embedding",
    "customer",
    "subscription",
    "card",
    "birth",
    "location",
    "user_agent",
    "transcript",
    "message",
    "voice",
    "consent",
)

# Known false positives: ``table.column`` -> why it is not PII.
HEURISTIC_ALLOWLIST: Mapping[str, str] = {
    "courses.program_name": "course topic typed by an Author, not a person's name",
    "generation_runs.program_name": "course topic typed by an Author, not a person's name",
    "cap_changes.cap_name": "config key of a cost cap",
    "documents.embedding": "RAG text embedding of course content, not a voice embedding",
}

# Column types that cannot hold a name, address, id string or recording
# (counters, amounts, timestamps such as ``email_sent_at``).
NON_PII_TYPES: tuple[type[sqltypes.TypeEngine[Any]], ...] = (
    sqltypes.Integer,
    sqltypes.Numeric,
    sqltypes.DateTime,
    sqltypes.Date,
    sqltypes.Time,
    sqltypes.Interval,
)

# Free-text attributes every entry must fill (Req 15.6).
REQUIRED_TEXT_ATTRIBUTES: tuple[str, ...] = ("purpose", "legal_basis", "encryption", "retention")

_HEURISTIC_RE = re.compile(
    r"(?:^|_)(" + "|".join(re.escape(word) for word in PII_NAME_HEURISTICS) + r")(?:e?s)?(?:_|$)"
)


class Registered(Protocol):
    """An egress client or storage location: an id and the categories it handles."""

    @property
    def id(self) -> str: ...

    @property
    def categories(self) -> Collection[str]: ...


def heuristic_match(column_name: str) -> str | None:
    """The :data:`PII_NAME_HEURISTICS` word found in ``column_name``, or None."""
    found = _HEURISTIC_RE.search(column_name.lower())
    return found.group(1) if found else None


def _skipped_by_heuristic(column: Column[Any]) -> bool:
    if column.foreign_keys and column.name.endswith("_id"):
        return True
    return isinstance(column.type, NON_PII_TYPES)


def _listed(entries: Mapping[str, Any], category: str, key: str) -> set[str]:
    entry = entries.get(category)
    if not isinstance(entry, Mapping):
        return set()
    values = entry.get(key)
    if not isinstance(values, list):
        return set()
    return {str(v) for v in values if v is not None}


def _blank(value: Any) -> bool:
    return value is None or not str(value).strip()


def _check_entries(
    entries: Mapping[str, Any],
    glossary: Sequence[str],
    retention_keys: Collection[str] | None,
) -> list[str]:
    problems = [f"category {cat}: no inventory entry" for cat in glossary if cat not in entries]
    problems += [
        f"category {cat}: not a Glossary category (ddi_ai.security.egress.PII_CATEGORIES)"
        for cat in entries
        if cat not in glossary
    ]
    for cat in glossary:
        entry = entries.get(cat)
        if cat not in entries:
            continue
        if not isinstance(entry, Mapping):
            problems.append(f"category {cat}: entry is not a mapping")
            continue
        problems += [f"category {cat}: empty {attr}" for attr in REQUIRED_TEXT_ATTRIBUTES if _blank(entry.get(attr))]
        locations = entry.get("locations")
        if not isinstance(locations, list) or not locations:
            problems.append(f"category {cat}: empty locations")
        roles = entry.get("roles")
        if not isinstance(roles, (Mapping, list)) or not roles:
            problems.append(f"category {cat}: empty roles")
        if not isinstance(entry.get("recipients"), list):
            problems.append(f"category {cat}: recipients must be a list ([] when nothing is sent)")
        key = entry.get("retention_key")
        if _blank(key):
            problems.append(f"category {cat}: empty retention_key (no configured Retention_Policy)")
        elif retention_keys is not None and key not in retention_keys:
            problems.append(f"category {cat}: unknown retention_key {key!r}")
    return problems


def _check_columns(
    metadata: MetaData,
    entries: Mapping[str, Any],
    glossary: Sequence[str],
    allowlist: Collection[str],
) -> list[str]:
    problems: list[str] = []
    for table in sorted(metadata.tables.values(), key=lambda t: t.name):
        for column in table.columns:
            ref = f"{table.name}.{column.name}"
            if "pii" not in column.info:
                word = heuristic_match(column.name)
                if word and ref not in allowlist and not _skipped_by_heuristic(column):
                    problems.append(
                        f"column {ref}: name matches PII heuristic {word!r} but declares no "
                        'info={"pii": ...} (set a Glossary category, or None once reviewed as not PII)'
                    )
                continue
            cat = column.info["pii"]
            if cat is None:
                continue
            if cat not in glossary:
                problems.append(f'column {ref}: info["pii"] = {cat!r} is not a Glossary category')
            elif ref not in _listed(entries, cat, "locations"):
                problems.append(f"column {ref} ({cat}): not listed under categories.{cat}.locations")
    return problems


def _check_registry(
    items: Iterable[Registered], entries: Mapping[str, Any], *, label: str, key: str
) -> list[str]:
    return [
        f"{label} {item.id} ({cat}): not listed under categories.{cat}.{key}"
        for item in items
        for cat in sorted(item.categories)
        if item.id not in _listed(entries, cat, key)
    ]


def check(
    inventory: Any,
    metadata: MetaData,
    *,
    categories: Sequence[str],
    egress_clients: Iterable[Registered],
    storage_locations: Iterable[Registered],
    retention_keys: Collection[str] | None = None,
    allowlist: Collection[str] = HEURISTIC_ALLOWLIST.keys(),
) -> list[str]:
    """Every problem found, one line each, naming the offender. Empty when the inventory is complete."""
    if not isinstance(inventory, Mapping) or not isinstance(inventory.get("categories"), Mapping):
        return ["inventory: top-level 'categories' mapping is missing"]
    entries: Mapping[str, Any] = inventory["categories"]
    return [
        *_check_entries(entries, categories, retention_keys),
        *_check_columns(metadata, entries, categories, allowlist),
        *_check_registry(egress_clients, entries, label="egress client", key="recipients"),
        *_check_registry(storage_locations, entries, label="storage location", key="locations"),
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_ROOT,
        help=f"repository root holding ddi_ai/ and {INVENTORY_RELPATH.as_posix()} (default: %(default)s)",
    )
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    # Imported after --root is on sys.path; importing tables registers them on Base.metadata.
    from ddi_ai.config.schema import RetentionSection
    from ddi_ai.db.tables import Base
    from ddi_ai.security.egress import EGRESS_CLIENTS, PII_CATEGORIES
    from ddi_ai.security.locations import STORAGE_LOCATIONS

    path = root / INVENTORY_RELPATH
    try:
        inventory = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        print(f"PII inventory check failed:\n  - inventory {path}: cannot be read ({exc.__class__.__name__})")
        return 1
    except yaml.YAMLError as exc:
        print(f"PII inventory check failed:\n  - inventory {path}: invalid YAML ({exc})")
        return 1

    problems = check(
        inventory,
        Base.metadata,
        categories=PII_CATEGORIES,
        egress_clients=EGRESS_CLIENTS,
        storage_locations=STORAGE_LOCATIONS,
        retention_keys={f"retention.{name}" for name in RetentionSection.model_fields},
    )
    if problems:
        print(f"PII inventory check failed ({len(problems)} problem(s), {INVENTORY_RELPATH.as_posix()}):")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print(f"PII inventory check passed ({INVENTORY_RELPATH.as_posix()}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
