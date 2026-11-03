"""Property test: Catalogue visibility (paid-access task 10.2; Req 10.1, 10.4, 10.5, 10.6).

A random world of course slugs is generated. Each slug may have a ``courses``
row (any status), a listing (catalogue with any ``for_sale`` flag, or custom
owned by one of three users) and per-course Plans (none, a valid one, an
invalid one, or an invalid one followed by a valid one). Each user holds random
Entitlements (course / all_catalogue / program_builder scopes, any status, a
validity window before, around or after ``NOW``), including course
Entitlements naming other users' custom courses.

:class:`CatalogueService` over :class:`InMemoryCatalogueStore` must agree with
an oracle computed directly from the generated world:

* the public Catalogue is exactly {published ∧ for sale ∧ valid per-course Plan}
  and each item carries only the public summary fields;
* each user's list is {catalogue courses covered by an Entitlement active at
  ``NOW``} ∪ {the user's own custom courses}, regardless of listing state;
* no list or preview contains another user's custom course;
* expired, revoked, not-yet-valid or past-window Entitlements change nothing.
"""

# Feature: paid-access-security-and-assistant, Property 52: Catalogue visibility

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.access.model import Entitlement, Scope
from ddi_ai.billing.catalogue import (
    PUBLIC_FIELDS,
    CatalogueService,
    CourseListing,
    CourseRecord,
    InMemoryCatalogueStore,
)
from ddi_ai.billing.plans import load_plans

NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
DAY = timedelta(days=1)
SLUGS = [f"course-{i}" for i in range(8)]
USERS = [str(uuid.UUID(int=i + 1)) for i in range(3)]
STATUSES = ["published", "draft", "review"]
PRICES = ["10.00", "49", "0.99", "120.50"]

COURSE_JSON = {
    "seasons": [
        {"lessons": [{"id": "s01e01", "duration_minutes": 5}, {"id": "s01e02", "duration_minutes": 7}]}
    ]
}


@dataclass(frozen=True)
class SlugSpec:
    slug: str
    has_course: bool
    status: str
    listing: str  # none | catalogue | custom
    for_sale: bool
    owner: int
    preview: bool
    plan: str  # none | valid | invalid | invalid_then_valid
    price: str


@dataclass(frozen=True)
class EntSpec:
    user: int
    scope: str  # course | all_catalogue | program_builder
    ref: str
    status: str
    valid_from: datetime | None
    valid_until: datetime | None

    def entitlement(self) -> Entitlement:
        scope = Scope.course(self.ref) if self.scope == "course" else Scope(self.scope)  # type: ignore[arg-type]
        return Entitlement(
            scope=scope, status=self.status, valid_from=self.valid_from, valid_until=self.valid_until  # type: ignore[arg-type]
        )

    def active_at(self, now: datetime) -> bool:
        """Oracle: status ``active`` and ``now`` in the half-open window ``[valid_from, valid_until)``."""
        return (
            self.status == "active"
            and (self.valid_from is None or self.valid_from <= now)
            and (self.valid_until is None or now < self.valid_until)
        )


def slug_spec(slug: str) -> st.SearchStrategy[SlugSpec]:
    return st.builds(
        SlugSpec,
        slug=st.just(slug),
        has_course=st.booleans(),
        status=st.sampled_from(STATUSES),
        listing=st.sampled_from(["none", "catalogue", "custom"]),
        for_sale=st.booleans(),
        owner=st.integers(0, len(USERS) - 1),
        preview=st.booleans(),
        plan=st.sampled_from(["none", "valid", "invalid", "invalid_then_valid"]),
        price=st.sampled_from(PRICES),
    )


WINDOW_STARTS = [None, NOW - DAY, NOW, NOW + DAY]
WINDOW_ENDS = [None, NOW - DAY, NOW, NOW + DAY]

ent_spec = st.builds(
    EntSpec,
    user=st.integers(0, len(USERS) - 1),
    scope=st.sampled_from(["course", "course", "all_catalogue", "program_builder"]),
    ref=st.sampled_from(SLUGS + ["not-a-course"]),
    status=st.sampled_from(["active", "active", "expired", "revoked"]),
    valid_from=st.sampled_from(WINDOW_STARTS),
    valid_until=st.sampled_from(WINDOW_ENDS),
)

world = st.tuples(st.tuples(*(slug_spec(s) for s in SLUGS)), st.lists(ent_spec, max_size=12))


def plan_entries(specs: tuple[SlugSpec, ...]) -> tuple[list[dict[str, Any]], dict[str, dict[str, str]]]:
    """Config entries, plus the oracle's valid Plan per slug (id, price text, currency)."""
    entries: list[dict[str, Any]] = []
    valid: dict[str, dict[str, str]] = {}
    for i, s in enumerate(specs):
        base = {"type": "course", "name": f"Plan {i}", "currency": "USD", "course_slug": s.slug}
        if s.plan in ("invalid", "invalid_then_valid"):
            entries.append({**base, "id": f"bad-{i}"})  # no price: rejected
        if s.plan in ("valid", "invalid_then_valid"):
            entries.append({**base, "id": f"plan-{i}", "price": s.price})
            valid[s.slug] = {"plan_id": f"plan-{i}", "price": s.price, "currency": "USD"}
    return entries, valid


def build_store(specs: tuple[SlugSpec, ...]) -> InMemoryCatalogueStore:
    courses = [
        CourseRecord(slug=s.slug, title=f"Title {s.slug}", status=s.status, level="beginner", course_json=COURSE_JSON)
        for s in specs
        if s.has_course
    ]
    listings = []
    for s in specs:
        previews = ("s01e01",) if s.preview else ()
        if s.listing == "catalogue":
            listings.append(CourseListing(slug=s.slug, kind="catalogue", for_sale=s.for_sale, preview_lessons=previews))
        elif s.listing == "custom":
            listings.append(CourseListing.custom(s.slug, USERS[s.owner]))
    return InMemoryCatalogueStore(courses=courses, listings=listings)


@settings(max_examples=200, deadline=None)
@given(world)
def test_catalogue_and_my_courses_match_oracle(w: tuple[tuple[SlugSpec, ...], list[EntSpec]]) -> None:
    """**Validates: Requirements 10.1, 10.4, 10.5, 10.6**"""
    specs, ents = w
    entries, valid_plans = plan_entries(specs)
    plans, _rejected = load_plans(entries)
    service = CatalogueService(build_store(specs), plans, clock=lambda: NOW)

    # Oracle sets
    exists = {s.slug: s for s in specs if s.has_course and s.listing != "none"}
    catalogue_slugs = {slug for slug, s in exists.items() if s.listing == "catalogue"}
    custom_owner = {slug: USERS[s.owner] for slug, s in exists.items() if s.listing == "custom"}
    listed = {
        slug
        for slug in catalogue_slugs
        if exists[slug].for_sale and exists[slug].status == "published" and slug in valid_plans
    }

    async def scenario() -> None:
        # Public Catalogue (Req 10.1, 10.5)
        items = await service.catalogue()
        slugs = [item["slug"] for item in items]
        assert len(slugs) == len(set(slugs))
        assert set(slugs) == listed
        for item in items:
            assert set(item) == PUBLIC_FIELDS  # public summary fields only
            expected = valid_plans[item["slug"]]
            assert (item["plan_id"], item["price"], item["currency"]) == (
                expected["plan_id"],
                expected["price"],
                expected["currency"],
            )
        assert not set(slugs) & set(custom_owner)

        for idx, user in enumerate(USERS):
            mine = [e for e in ents if e.user == idx]
            active = [e for e in mine if e.active_at(NOW)]
            all_catalogue = any(e.scope == "all_catalogue" for e in active)
            course_refs = {e.ref for e in active if e.scope == "course"}
            covered = {slug for slug in catalogue_slugs if all_catalogue or slug in course_refs}
            own = {slug for slug, owner in custom_owner.items() if owner == user}
            others = {slug for slug, owner in custom_owner.items() if owner != user}

            result = await service.my_courses(user, [e.entitlement() for e in mine])
            got = result.slugs
            # Covered catalogue ∪ own custom courses, independent of listing state (Req 10.4, 10.5)
            assert len(got) == len(set(got))
            assert set(got) == covered | own
            # Never another user's custom course (Req 10.4)
            assert not set(got) & others
            preview_slugs = {e.slug for e, _ids in result.previews}
            assert preview_slugs <= listed
            assert not preview_slugs & set(got)
            assert not preview_slugs & others
            body = result.body()
            assert not {c["slug"] for c in body["courses"]} & others
            assert not {p["slug"] for p in body["previews"]} & others

            # Expired, revoked or out-of-window Entitlements don't count (Req 10.6)
            only_active = await service.my_courses(user, [e.entitlement() for e in active])
            assert only_active.slugs == got
            if not active:
                assert set(got) == own

    asyncio.run(scenario())
