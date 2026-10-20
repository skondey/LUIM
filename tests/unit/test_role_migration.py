"""Unit tests for the account role migration (Req 12.6, 12.7; migration 0005).

Example-based; the idempotence property lives in
tests/accounts/test_role_migration_property.py (task 2.2).
"""

from __future__ import annotations

import uuid

import pytest

from ddi_ai.accounts.role_migration import VALID_ROLES, migrate_role, migrate_roles


def _row(role: object, **extra: object) -> dict[str, object]:
    return {"id": uuid.uuid4(), "role": role, **extra}


def test_valid_roles_match_db_check_constraint():
    from ddi_ai.db.tables import USER_ROLES

    assert VALID_ROLES == frozenset(USER_ROLES)


@pytest.mark.parametrize("role", ["student", "lecturer", "admin"])
def test_valid_roles_are_kept(role):
    rows = [_row(role)]
    migrated, orphaned = migrate_roles(rows)
    assert migrated == rows
    assert orphaned == []


@pytest.mark.parametrize("role", ["superuser", "Admin", " admin", "ADMIN", "", "learner", "author", 1, True])
def test_unknown_roles_become_none_and_are_listed(role):
    row = _row(role)
    migrated, orphaned = migrate_roles([row])
    assert migrated[0]["role"] is None
    assert orphaned == [str(row["id"])]


def test_none_role_is_left_alone_and_not_listed():
    row = _row(None)
    migrated, orphaned = migrate_roles([row])
    assert migrated == [row]
    assert orphaned == []


def test_mixed_rows_keep_order_and_list_only_unknown_ids():
    rows = [_row("admin"), _row("owner"), _row("student"), _row(None), _row("guest"), _row("lecturer")]
    migrated, orphaned = migrate_roles(rows)
    assert [r["role"] for r in migrated] == ["admin", None, "student", None, None, "lecturer"]
    assert [r["id"] for r in migrated] == [r["id"] for r in rows]
    assert orphaned == [str(rows[1]["id"]), str(rows[4]["id"])]


def test_other_fields_are_copied_and_input_is_not_mutated():
    row = _row("root", email="learner@example.com", password_hash="$argon2id$v=19$x", is_active=True)
    original = dict(row)
    migrated, _ = migrate_roles([row])
    assert row == original
    assert migrated[0] is not row
    assert {k: v for k, v in migrated[0].items() if k != "role"} == {
        k: v for k, v in original.items() if k != "role"
    }


def test_second_run_changes_nothing():
    rows = [_row("admin"), _row("owner"), _row("student"), _row(None), _row("lecturer")]
    once, orphaned_once = migrate_roles(rows)
    twice, orphaned_twice = migrate_roles(once)
    assert twice == once
    assert orphaned_once == [str(rows[1]["id"])]
    assert orphaned_twice == []


def test_empty_input():
    assert migrate_roles([]) == ([], [])


def test_accepts_any_iterable_of_mappings():
    rows = (_row("admin"), _row("x"))
    migrated, orphaned = migrate_roles(r for r in rows)
    assert [r["role"] for r in migrated] == ["admin", None]
    assert orphaned == [str(rows[1]["id"])]


def test_ids_are_reported_as_strings():
    _, orphaned = migrate_roles([{"id": 7, "role": "x"}])
    assert orphaned == ["7"]


def test_migrate_role_single_value():
    assert migrate_role("lecturer") == "lecturer"
    assert migrate_role("Lecturer") is None
    assert migrate_role(None) is None
