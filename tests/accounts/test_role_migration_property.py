"""Property 54: Role migration idempotence (task 2.2).

Generates user rows with arbitrary stored roles (valid names, near-misses such as
``"Admin"`` or ``" admin"``, arbitrary text and ``None``) plus credential and
owned-data columns, and checks :func:`migrate_roles` against the design.
"""

from __future__ import annotations

import copy

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.accounts.role_migration import VALID_ROLES, migrate_roles

# --- strategies ---------------------------------------------------------------------------

_near_misses = st.sampled_from(sorted(VALID_ROLES)).flatmap(
    lambda r: st.sampled_from([r.upper(), r.title(), f" {r}", f"{r} ", f"{r}s", r[:-1]])
)

roles = st.one_of(
    st.sampled_from(sorted(VALID_ROLES)),
    _near_misses,
    st.sampled_from(["learner", "author", "Learner", "Author", "", "superuser"]),
    st.text(max_size=12),
    st.none(),
)

ids = st.one_of(st.uuids().map(str), st.integers(min_value=1, max_value=10**9))

rows = st.lists(
    st.fixed_dictionaries(
        {
            "id": ids,
            "role": roles,
            "email": st.emails(),
            "password_hash": st.text(min_size=1, max_size=40),
            "mfa_secret": st.one_of(st.none(), st.text(max_size=32)),
            "owned_courses": st.lists(st.text(max_size=10), max_size=3),
        }
    ),
    max_size=20,
)


# --- property -----------------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 54: Role migration idempotence
@settings(max_examples=200)
@given(rows)
def test_role_migration_idempotence(users):
    """Valid roles kept, unknown roles cleared and listed, other data kept, f(f(x)) == f(x).

    **Validates: Requirements 12.6, 12.7**
    """
    original = copy.deepcopy(users)

    migrated, orphaned = migrate_roles(users)

    # Input rows are not mutated.
    assert users == original

    # Same rows, same order; every non-role column (id, credentials, owned data) unchanged.
    assert len(migrated) == len(users)
    for before, after in zip(users, migrated):
        assert after.keys() == before.keys()
        assert {k: v for k, v in after.items() if k != "role"} == {
            k: v for k, v in before.items() if k != "role"
        }
        if before["role"] in VALID_ROLES:
            assert after["role"] == before["role"]
        else:
            assert after["role"] is None

    # Exactly the rows whose non-null role was unknown are listed, in input order.
    assert orphaned == [
        str(u["id"]) for u in users if u["role"] is not None and u["role"] not in VALID_ROLES
    ]

    # Running twice equals running once, and nothing is reported the second time.
    again, orphaned_again = migrate_roles(migrated)
    assert again == migrated
    assert orphaned_again == []
