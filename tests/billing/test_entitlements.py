"""Unit tests for ddi_ai.billing.entitlements (Req 7.2, 7.3, 9.3, 9.4, 9.5, 13.1)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest

from ddi_ai.access.model import Entitlement, Scope
from ddi_ai.billing.entitlements import (
    EntitlementNotFound,
    EntitlementValueError,
    InMemoryEntitlementStore,
)

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
TICK = timedelta(microseconds=1)
COURSE = Scope.course("docker")
ALL = Scope.all_catalogue()
BUILDER = Scope.program_builder()


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(clock: Clock) -> InMemoryEntitlementStore:
    return InMemoryEntitlementStore(clock=clock)


@pytest.fixture
def user() -> uuid.UUID:
    return uuid.uuid4()


def scopes(store: InMemoryEntitlementStore, user: uuid.UUID, now: datetime) -> set[Scope]:
    return {e.scope for e in store.active_scopes(user, now)}


# --- validity windows -------------------------------------------------------------------


def test_window_is_half_open(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    end = T0 + timedelta(days=30)
    store.grant(user, COURSE, source="purchase", source_ref=uuid.uuid4(), valid_until=end)

    assert scopes(store, user, T0 - TICK) == set()  # before valid_from
    assert scopes(store, user, T0) == {COURSE}  # valid_from is inclusive
    assert scopes(store, user, end - TICK) == {COURSE}
    assert scopes(store, user, end) == set()  # valid_until is exclusive


def test_open_ended_and_future_start(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    store.grant(user, ALL, source="admin_grant")  # valid_from defaults to now, no end
    later = T0 + timedelta(days=7)
    store.grant(user, BUILDER, source="admin_grant", valid_from=later)

    assert scopes(store, user, T0) == {ALL}
    assert scopes(store, user, later) == {ALL, BUILDER}
    assert scopes(store, user, T0 + timedelta(days=3650)) == {ALL, BUILDER}


def test_datetimes_are_normalised_to_utc(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    plus2 = timezone(timedelta(hours=2))
    change = store.grant(user, COURSE, source="admin_grant", valid_until=datetime(2026, 12, 2, 14, 0, tzinfo=plus2))
    assert change.after.valid_until == datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    assert change.after.valid_from == T0


# --- grant validation -------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"source": "purchase"},  # purchase needs a source_ref
        {"source": "subscription", "source_ref": uuid.uuid4()},  # subscription needs valid_until
        {"source": "gift"},
        {"source": "admin_grant", "valid_until": T0},  # end must be later than start
        {"source": "admin_grant", "valid_from": T0 - timedelta(days=2), "valid_until": T0 - timedelta(days=1)},
        {"source": "admin_grant", "valid_until": datetime(2027, 1, 1)},  # naive datetime
        {"source": "purchase", "source_ref": "not-a-uuid"},
    ],
)
def test_invalid_grants_are_refused(store: InMemoryEntitlementStore, user: uuid.UUID, kwargs: dict) -> None:
    with pytest.raises(EntitlementValueError):
        store.grant(user, COURSE, **kwargs)
    assert store.entitlements(user) == []


def test_scope_must_be_a_scope(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    with pytest.raises(EntitlementValueError):
        store.grant(user, "course:docker", source="admin_grant")  # type: ignore[arg-type]


# --- idempotent grants ------------------------------------------------------------------


def test_same_purchase_twice_gives_one_entitlement(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    purchase = uuid.uuid4()
    first = store.grant(user, COURSE, source="purchase", source_ref=purchase)
    again = store.grant(user, COURSE, source="purchase", source_ref=str(purchase))

    assert first.created and first.action == "created"
    assert again.action == "unchanged" and not again.changed
    assert again.after == first.after
    assert len(store.entitlements(user)) == 1


def test_one_reference_may_grant_several_scopes(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    sub = uuid.uuid4()
    end = T0 + timedelta(days=30)
    store.grant(user, ALL, source="subscription", source_ref=sub, valid_until=end)
    store.grant(user, BUILDER, source="subscription", source_ref=sub, valid_until=end)
    assert len(store.entitlements(user)) == 2


def test_admin_grants_without_reference_are_not_deduplicated(
    store: InMemoryEntitlementStore, user: uuid.UUID
) -> None:
    store.grant(user, COURSE, source="admin_grant")
    store.grant(user, COURSE, source="admin_grant")
    assert len(store.entitlements(user)) == 2


def test_subscription_renewal_moves_window_end(
    store: InMemoryEntitlementStore, clock: Clock, user: uuid.UUID
) -> None:
    sub = uuid.uuid4()
    period1, period2 = T0 + timedelta(days=30), T0 + timedelta(days=60)
    first = store.grant(user, ALL, source="subscription", source_ref=sub, valid_until=period1)

    clock.now = period1 + timedelta(minutes=5)
    assert [c.after.status for c in store.expire()] == ["expired"]

    renewed = store.grant(user, ALL, source="subscription", source_ref=sub, valid_until=period2)
    assert renewed.action == "renewed"
    assert renewed.after.id == first.after.id
    assert renewed.after.status == "active"
    assert renewed.after.valid_from == T0 and renewed.after.valid_until == period2
    assert scopes(store, user, clock.now) == {ALL}
    assert len(store.entitlements(user)) == 1


def test_revoked_stays_revoked_on_repeat_grant(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    purchase, sub = uuid.uuid4(), uuid.uuid4()
    store.grant(user, COURSE, source="purchase", source_ref=purchase)
    store.grant(user, ALL, source="subscription", source_ref=sub, valid_until=T0 + timedelta(days=30))
    store.revoke_source(user, "purchase", purchase)
    store.revoke_source(user, "subscription", sub)

    assert store.grant(user, COURSE, source="purchase", source_ref=purchase).after.status == "revoked"
    again = store.grant(user, ALL, source="subscription", source_ref=sub, valid_until=T0 + timedelta(days=60))
    assert again.action == "unchanged" and again.after.status == "revoked"
    assert scopes(store, user, T0) == set()


# --- revoke -----------------------------------------------------------------------------


def test_revoke_ends_access_and_is_idempotent(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    granted = store.grant(user, COURSE, source="admin_grant").after
    change = store.revoke(user, granted.id)

    assert change.action == "revoked"
    assert change.before == granted and change.after.status == "revoked"
    assert scopes(store, user, T0) == set()
    assert store.revoke(user, str(granted.id)).action == "unchanged"


def test_revoke_hides_other_users_entitlements(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    granted = store.grant(user, COURSE, source="admin_grant").after
    with pytest.raises(EntitlementNotFound):
        store.revoke(uuid.uuid4(), granted.id)
    with pytest.raises(EntitlementNotFound):
        store.revoke(user, uuid.uuid4())
    with pytest.raises(EntitlementNotFound):
        store.revoke(user, "nope")
    assert store.entitlements(user)[0].status == "active"


def test_revoke_source_revokes_only_that_purchase(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    refunded, kept = uuid.uuid4(), uuid.uuid4()
    store.grant(user, COURSE, source="purchase", source_ref=refunded)
    store.grant(user, Scope.course("kubernetes"), source="purchase", source_ref=kept)

    changes = store.revoke_source(user, "purchase", refunded)
    assert [(c.before.status, c.after.status, c.after.scope) for c in changes] == [("active", "revoked", COURSE)]
    assert scopes(store, user, T0) == {Scope.course("kubernetes")}
    assert store.revoke_source(user, "purchase", refunded) == []  # redelivery changes nothing


# --- expire -----------------------------------------------------------------------------


def test_expire_boundaries(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    end = T0 + timedelta(days=30)
    ended = store.grant(user, ALL, source="subscription", source_ref=uuid.uuid4(), valid_until=end).after
    store.grant(user, COURSE, source="purchase", source_ref=uuid.uuid4())  # open-ended
    revoked = store.grant(user, BUILDER, source="admin_grant", valid_until=end).after
    store.revoke(user, revoked.id)

    assert store.expire(end - TICK) == []
    changes = store.expire(end)
    assert len(changes) == 1
    assert changes[0].before == ended and changes[0].after.status == "expired"
    assert store.expire(end + timedelta(days=1)) == []  # already expired; revoked untouched
    statuses = {r.scope: r.status for r in store.entitlements(user)}
    assert statuses == {ALL: "expired", COURSE: "active", BUILDER: "revoked"}


def test_expire_can_be_limited_to_one_user(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    other = uuid.uuid4()
    end = T0 + timedelta(days=1)
    for uid in (user, other):
        store.grant(uid, COURSE, source="admin_grant", valid_until=end)
    assert len(store.expire(end, user_id=user)) == 1
    assert store.entitlements(other)[0].status == "active"


# --- scopes mapping for the Access_Gate -------------------------------------------------


async def test_active_scopes_are_gate_entitlements(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    end = T0 + timedelta(days=30)
    store.grant(user, ALL, source="subscription", source_ref=uuid.uuid4(), valid_until=end)
    store.grant(user, BUILDER, source="admin_grant")
    store.grant(uuid.uuid4(), Scope.course("other"), source="admin_grant")  # someone else's

    active = store.active_scopes(user, T0)
    assert active == frozenset(
        {
            Entitlement(scope=ALL, status="active", valid_from=T0, valid_until=end),
            Entitlement(scope=BUILDER, status="active", valid_from=T0, valid_until=None),
        }
    )
    assert await store.active(str(user), T0) == active  # EntitlementSource protocol

    # What the Gate checks with them (Req 7.2, 7.3).
    assert any(e.grants(Scope.course("docker"), T0) for e in active)  # all-catalogue covers a course
    assert any(e.grants(BUILDER, T0) for e in active)
    assert not any(e.grants(BUILDER, T0) for e in store.active_scopes(uuid.uuid4(), T0))
    assert not any(e.grants(Scope.course("docker"), end) for e in store.active_scopes(user, end))


def test_course_scope_does_not_cover_other_courses(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    store.grant(user, COURSE, source="purchase", source_ref=uuid.uuid4())
    active = store.active_scopes(user, T0)
    assert any(e.grants(COURSE, T0) for e in active)
    assert not any(e.grants(Scope.course("kubernetes"), T0) for e in active)
    assert not any(e.grants(BUILDER, T0) for e in active)


def test_snapshot_is_json_ready(store: InMemoryEntitlementStore, user: uuid.UUID) -> None:
    purchase = uuid.uuid4()
    record = store.grant(user, COURSE, source="purchase", source_ref=purchase).after
    assert record.snapshot() == {
        "id": str(record.id),
        "scope_kind": "course",
        "scope_ref": "docker",
        "source": "purchase",
        "source_ref": str(purchase),
        "status": "active",
        "valid_from": T0.isoformat(),
        "valid_until": None,
    }
