"""Property test: Admin actions are audited or not applied (paid-access task 11.3).

Requirements: 13.2, 20.8.

A root Admin acts on up to three other users (each with one Session). A random
sequence of Entitlement grants, revocations (of an existing Entitlement or an
unknown id), Credit adjustments, deactivations and role changes runs through
:class:`AdminService` over the in-memory Auth_Service stack and
:class:`InMemoryAdminStore`. Before each action the shared Audit_Log is randomly
made unavailable (a write outage) or left working.

For every action the observable state (roles, active flags, Entitlements,
ledger rows and balances, epochs and Session revocations) changes if and only
if a new success entry for that action and target was persisted (entries
marked ``unchanged`` record a no-op). When the Audit_Log is down, the action is
refused, nothing changes and no entry is persisted.
"""

# Feature: paid-access-security-and-assistant, Property 55: Admin actions are audited or not applied

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from ddi_ai.access.model import Scope  # noqa: E402
from ddi_ai.accounts.service import ACTION_DEACTIVATE, ACTION_ROLE_CHANGE, ROLE_ADMIN, AdminActionRejected  # noqa: E402
from ddi_ai.admin import (  # noqa: E402
    ACTION_CREDIT_ADJUST,
    ACTION_ENTITLEMENT_GRANT,
    ACTION_ENTITLEMENT_REVOKE,
    AdminService,
    CapLimitsCache,
    InMemoryAdminStore,
)
from ddi_ai.billing.caps import CapLimits  # noqa: E402
from ddi_ai.security.audit import AuditError  # noqa: E402
from tests.api.auth_stack import INDEX_KEY, AuthStack, build_auth_stack  # noqa: E402

REASON = "support case 1234 resolved"
IP = "203.0.113.7"
STORED_ROLES = ("admin", "lecturer", "student")
SCOPES = (Scope.course("course-a"), Scope.all_catalogue(), Scope.program_builder())
ACTIONS = {
    "grant": ACTION_ENTITLEMENT_GRANT,
    "revoke": ACTION_ENTITLEMENT_REVOKE,
    "adjust": ACTION_CREDIT_ADJUST,
    "deactivate": ACTION_DEACTIVATE,
    "role": ACTION_ROLE_CHANGE,
}


# --- strategies -----------------------------------------------------------------------------

target = st.integers(1, 3)
amounts = st.integers(-100_000, 100_000).filter(lambda n: n != 0)
admin_actions = st.one_of(
    st.tuples(st.just("grant"), target, st.tuples(st.sampled_from(SCOPES), st.booleans())),
    st.tuples(st.just("revoke"), target, st.integers(0, 3)),
    st.tuples(st.just("adjust"), target, amounts),
    st.tuples(st.just("deactivate"), target, st.none()),
    st.tuples(st.just("role"), target, st.sampled_from(STORED_ROLES)),
)
operations = st.lists(st.tuples(admin_actions, st.booleans()), min_size=1, max_size=20)  # (action, audit_log_up)
other_roles = st.lists(st.sampled_from(STORED_ROLES), min_size=1, max_size=3)


# --- helpers --------------------------------------------------------------------------------


def build_admin(stack: AuthStack) -> tuple[AdminService, InMemoryAdminStore]:
    store = InMemoryAdminStore(accounts=stack.accounts, audit=stack.audit, clock=stack.clock)
    service = AdminService(
        store,
        auth=stack.service,
        accounts=stack.accounts,
        envelope=stack.service.envelope,
        caps=CapLimitsCache(CapLimits(gen_user=Decimal("10"), gen_platform=Decimal("500"))),
        index_key=INDEX_KEY,
        clock=stack.clock,
    )
    return service, store


def entitlements(store: InMemoryAdminStore, uid: uuid.UUID) -> list[Any]:
    return sorted(store.entitlements.entitlements(uid), key=lambda r: str(r.id))


def state(stack: AuthStack, store: InMemoryAdminStore, uids: list[uuid.UUID]) -> tuple[Any, ...]:
    accounts = stack.accounts.accounts
    sessions = stack.session_store
    return (
        tuple((accounts[u].role, accounts[u].is_active) for u in uids),
        tuple(tuple(entitlements(store, u)) for u in uids),
        tuple(tuple(store.ledger.entries(u)) for u in uids),
        tuple(store.ledger.balance(u) for u in uids),
        tuple(sessions.epochs.get(u, 0) for u in uids),
        tuple(sorted((str(s.id), s.revoked_at) for s in sessions.sessions.values())),
    )


async def perform(
    admin: AdminService, store: InMemoryAdminStore, stack: AuthStack,
    root: uuid.UUID, kind: str, uid: uuid.UUID, arg: Any,
) -> None:
    if kind == "grant":
        scope, bounded = arg
        until = stack.clock() + timedelta(days=30) if bounded else None
        await admin.grant_entitlement(root, uid, scope, reason=REASON, valid_until=until, ip=IP)
    elif kind == "revoke":
        records = entitlements(store, uid)
        eid = records[arg].id if arg < len(records) else uuid.uuid4()
        await admin.revoke_entitlement(root, uid, eid, reason=REASON, ip=IP)
    elif kind == "adjust":
        await admin.adjust_credits(root, uid, arg, reason=REASON, ip=IP)
    elif kind == "deactivate":
        await admin.deactivate(root, uid, REASON, ip=IP)
    else:
        await admin.change_role(root, uid, arg, REASON, ip=IP)


# --- property -------------------------------------------------------------------------------


@settings(max_examples=60, deadline=None)
@given(others=other_roles, ops=operations)
def test_admin_change_is_persisted_iff_its_audit_entry_is(
    others: list[str], ops: list[tuple[tuple[Any, ...], bool]]
) -> None:
    """**Validates: Requirements 13.2, 20.8**"""

    async def run() -> None:
        stack = build_auth_stack()
        admin, store = build_admin(stack)
        root = stack.add_account("root@example.com", ROLE_ADMIN)
        uids = [root, *(stack.add_account(f"user{i}@example.com", role) for i, role in enumerate(others))]
        for uid in uids:
            await stack.sessions.create(uid)

        for (kind, target_i, arg), audit_up in ops:
            uid = uids[1 + (target_i - 1) % (len(uids) - 1)]
            before = state(stack, store, uids)
            seen = len(stack.audit.records)
            stack.audit.unavailable = not audit_up
            refused: Exception | None = None
            try:
                await perform(admin, store, stack, root, kind, uid, arg)
            except (AdminActionRejected, AuditError) as exc:
                refused = exc
            finally:
                stack.audit.unavailable = False

            new = stack.audit.records[seen:]
            changed = state(stack, store, uids) != before
            audited = any(
                r.outcome == "success" and r.action == ACTIONS[kind] and r.target_id == str(uid)
                and not r.details.get("unchanged")
                for r in new
            )
            assert changed == audited, (kind, audit_up, changed, audited)
            if not audit_up:
                assert refused is not None, kind
                if isinstance(refused, AdminActionRejected):
                    assert refused.code == "not_recorded", (kind, refused.code)
                assert not changed and new == [], kind
            elif changed:
                assert refused is None, (kind, refused)

    asyncio.run(run())
