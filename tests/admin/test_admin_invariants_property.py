"""Property test: Admin invariants (paid-access task 11.2).

Requirements: 12.5, 13.7.

A root Admin plus up to four users with random stored roles each hold one
Session. A random sequence of role changes (valid aliases and invalid values)
and deactivations, each made by a random acting user against a random target,
runs through :class:`AdminService` over the in-memory Auth_Service stack. A
plain model predicts the outcome of every action:

* ``forbidden``          the acting user is not an active Admin;
* ``invalid_role``       the role is not one of the accepted names;
* ``self_deactivation``  an Admin deactivates their own account;
* ``unchanged``          the role is already set / the account is already inactive;
* ``last_admin``         the target is the only active Admin;
* ``changed``            role or active flag updated, the target's epoch raised
  and its Sessions revoked (Security_Event).

After every action the platform has at least one active Admin and the roles,
active flags, epochs and Session revocations equal the model, so a refused
action leaves roles and Sessions unchanged.
"""

# Feature: paid-access-security-and-assistant, Property 53: Admin invariants

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from ddi_ai.accounts.service import ROLE_ADMIN, ROLE_ALIASES, AdminActionRejected  # noqa: E402
from ddi_ai.admin import AdminService, CapLimitsCache, InMemoryAdminStore  # noqa: E402
from ddi_ai.billing.caps import CapLimits  # noqa: E402
from tests.api.auth_stack import INDEX_KEY, AuthStack, build_auth_stack  # noqa: E402

REASON = "support case 1234 resolved"
IP = "203.0.113.7"
STORED_ROLES = ("admin", "lecturer", "student")
INVALID_ROLES: tuple[Any, ...] = ("Admin", "ADMIN", "root", "", "superuser", None, 3)
MAX_USERS = 5


def build_admin(stack: AuthStack) -> AdminService:
    return AdminService(
        InMemoryAdminStore(accounts=stack.accounts, audit=stack.audit, clock=stack.clock),
        auth=stack.service,
        accounts=stack.accounts,
        envelope=stack.service.envelope,
        caps=CapLimitsCache(CapLimits(gen_user=Decimal("10"), gen_platform=Decimal("500"))),
        index_key=INDEX_KEY,
        clock=stack.clock,
    )


# --- strategies -----------------------------------------------------------------------------

index = st.integers(0, MAX_USERS - 1)
role_values = st.sampled_from(tuple(ROLE_ALIASES) + INVALID_ROLES)
operations = st.lists(
    st.one_of(
        st.tuples(st.just("role"), index, index, role_values),
        st.tuples(st.just("deactivate"), index, index, st.none()),
    ),
    min_size=1,
    max_size=25,
)
other_roles = st.lists(st.sampled_from(STORED_ROLES), min_size=1, max_size=MAX_USERS - 1)


# --- model ----------------------------------------------------------------------------------


class Model:
    def __init__(self, uids: list[uuid.UUID], roles: list[str]) -> None:
        self.uids = uids
        self.roles = dict(zip(uids, roles, strict=True))
        self.active = dict.fromkeys(uids, True)
        self.epochs = dict.fromkeys(uids, 0)
        self.revoked: set[uuid.UUID] = set()

    def active_admins(self) -> list[uuid.UUID]:
        return [u for u in self.uids if self.roles[u] == ROLE_ADMIN and self.active[u]]

    def expect(self, kind: str, actor: uuid.UUID, target: uuid.UUID, value: Any) -> str:
        if self.roles[actor] != ROLE_ADMIN or not self.active[actor]:
            return "forbidden"
        admins = self.active_admins()
        if kind == "role":
            new = ROLE_ALIASES.get(value) if isinstance(value, str) else None
            if new is None:
                return "invalid_role"
            if self.roles[target] == new:
                return "unchanged"
            if target in admins and len(admins) <= 1:
                return "last_admin"
            return "changed"
        if target == actor:
            return "self_deactivation"
        if not self.active[target]:
            return "unchanged"
        if target in admins and len(admins) <= 1:
            return "last_admin"
        return "changed"

    def apply(self, kind: str, target: uuid.UUID, value: Any) -> None:
        if kind == "role":
            self.roles[target] = ROLE_ALIASES[value]
        else:
            self.active[target] = False
        self.epochs[target] += 1
        self.revoked.add(target)

    def snapshot(self) -> tuple[Any, ...]:
        return (
            tuple((self.roles[u], self.active[u]) for u in self.uids),
            tuple(self.epochs[u] for u in self.uids),
            tuple(u in self.revoked for u in self.uids),
        )


def observed(stack: AuthStack, uids: list[uuid.UUID], sessions: dict[uuid.UUID, uuid.UUID]) -> tuple[Any, ...]:
    accounts = stack.accounts.accounts
    store = stack.session_store
    return (
        tuple((accounts[u].role, accounts[u].is_active) for u in uids),
        tuple(store.epochs.get(u, 0) for u in uids),
        tuple(store.sessions[sessions[u]].revoked_at is not None for u in uids),
    )


def active_admin_count(stack: AuthStack) -> int:
    return sum(
        1 for a in stack.accounts.accounts.values()
        if a.role == ROLE_ADMIN and a.is_active and a.deletion_state is None
    )


# --- property -------------------------------------------------------------------------------


@settings(max_examples=60, deadline=None)
@given(others=other_roles, ops=operations)
def test_admin_invariants_hold_for_any_action_sequence(others: list[str], ops: list[tuple[Any, ...]]) -> None:
    """**Validates: Requirements 12.5, 13.7**"""

    async def run() -> None:
        stack = build_auth_stack()
        admin = build_admin(stack)
        roles = [ROLE_ADMIN, *others]
        uids = [stack.add_account(f"user{i}@example.com", role) for i, role in enumerate(roles)]
        sessions: dict[uuid.UUID, uuid.UUID] = {}
        for uid in uids:
            before = set(stack.session_store.sessions)
            await stack.sessions.create(uid)
            [sid] = set(stack.session_store.sessions) - before
            sessions[uid] = sid
        model = Model(uids, roles)
        assert observed(stack, uids, sessions) == model.snapshot()

        for kind, actor_i, target_i, value in ops:
            actor, target = uids[actor_i % len(uids)], uids[target_i % len(uids)]
            expected = model.expect(kind, actor, target, value)
            try:
                if kind == "role":
                    result = await admin.change_role(actor, target, value, REASON, ip=IP)
                else:
                    result = await admin.deactivate(actor, target, REASON, ip=IP)
            except AdminActionRejected as exc:
                assert exc.code == expected, (kind, expected, exc.code)
            else:
                assert result.status == expected, (kind, expected, result.status)
                if expected == "changed":
                    model.apply(kind, target, value)

            assert active_admin_count(stack) >= 1
            assert observed(stack, uids, sessions) == model.snapshot()

    asyncio.run(run())
