"""Catalogue listing, my-courses and Preview_Lessons (paid-access task 10.1).

Example tests over :class:`InMemoryCatalogueStore` and real Plans from
``load_plans``. Requirements: 7.1, 7.10, 10.1-10.7, 11.7.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ddi_ai.access.model import Entitlement, Scope
from ddi_ai.api.catalogue import ConfigCatalogue
from ddi_ai.billing.catalogue import (
    MY_COURSE_FIELDS,
    PUBLIC_FIELDS,
    SUMMARY_MAX,
    CatalogueEntry,
    CatalogueService,
    CourseListing,
    CourseRecord,
    InMemoryCatalogueStore,
    ListingConflict,
    course_duration_minutes,
    course_plans,
    course_summary_text,
    course_thumbnail,
    is_listed,
    preview_assets,
    preview_lesson_ids,
    truncate_summary,
)
from ddi_ai.billing.plans import load_plans

T0 = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
ALICE = str(uuid.uuid4())
BOB = str(uuid.uuid4())

PLAN_ENTRIES = [
    {"id": "docker-course", "type": "course", "name": "Docker", "price": "49.00", "currency": "USD",
     "course_slug": "docker"},
    {"id": "docker-dup", "type": "course", "name": "Docker again", "price": "1.00", "currency": "USD",
     "course_slug": "docker"},
    {"id": "git-course", "type": "course", "name": "Git", "price": "19.50", "currency": "EUR", "course_slug": "git"},
    {"id": "k8s-course", "type": "course", "name": "K8s", "price": "79", "currency": "USD", "course_slug": "k8s"},
    {"id": "pro", "type": "subscription", "name": "Pro", "price": "9.99", "currency": "USD", "period_months": 1},
    {"id": "broken", "type": "course", "name": "No price", "currency": "USD", "course_slug": "linux"},
]


def course_json(slug: str, *, lessons: int = 2, minutes: Any = 10, summary: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "slug": slug,
        "learning_outcomes": [{"id": "lo-01", "description": f"Use {slug} daily"}],
        "seasons": [
            {
                "number": 1,
                "title": "Basics",
                "summary": f"Getting started with {slug}.",
                "lessons": [
                    {"id": f"s01e{i:02d}", "title": f"Lesson {i}", "duration_minutes": minutes,
                     "assets": {"captions_vtt": f"courses/{slug}/captions/s01e{i:02d}.vtt"}}
                    for i in range(1, lessons + 1)
                ],
            }
        ],
        "promo_thumbnail": {"key": f"courses/{slug}/thumbs/promo.png", "alt_text": f"{slug} course cover"},
    }
    if summary is not None:
        data["summary"] = summary
    return data


def course(slug: str, *, status: str = "published", title: str | None = None, **kw: Any) -> CourseRecord:
    return CourseRecord(slug=slug, title=title or slug.title(), status=status, level="beginner",
                        course_json=course_json(slug, **kw))


def catalogue_listing(slug: str, *, for_sale: bool = True, previews: tuple[str, ...] = ()) -> CourseListing:
    return CourseListing(slug=slug, kind="catalogue", for_sale=for_sale, preview_lessons=previews)


@pytest.fixture
def store() -> InMemoryCatalogueStore:
    return InMemoryCatalogueStore(
        courses=[
            course("docker", title="Docker"),
            course("git", title="Git"),
            course("k8s", title="Kubernetes", status="review"),  # unpublished
            course("linux", title="Linux"),  # only an invalid Plan
            course("rust", title="Rust"),  # for sale, no Plan
            course("alice-py", title="Alice's Python", status="draft"),
            course("bob-go", title="Bob's Go"),
        ],
        listings=[
            catalogue_listing("docker", previews=("s01e01", "s09e09")),
            catalogue_listing("git", for_sale=False),
            catalogue_listing("k8s"),
            catalogue_listing("linux"),
            catalogue_listing("rust"),
            CourseListing.custom("alice-py", ALICE),
            CourseListing.custom("bob-go", BOB),
        ],
    )


@pytest.fixture
def service(store: InMemoryCatalogueStore) -> CatalogueService:
    plans, _rejected = load_plans(PLAN_ENTRIES)
    return CatalogueService(store, plans, clock=lambda: T0)


def ent(scope: Scope, *, status: str = "active", until: datetime | None = None) -> Entitlement:
    return Entitlement(scope=scope, status=status, valid_from=T0 - timedelta(days=1), valid_until=until)  # type: ignore[arg-type]


# ------------------------------------------------------------------ listing rule


def test_listing_needs_published_for_sale_and_a_valid_plan() -> None:
    plans = course_plans(load_plans(PLAN_ENTRIES)[0])
    assert set(plans) == {"docker", "git", "k8s"}  # "broken" was rejected; subscriptions ignored
    assert plans["docker"].id == "docker-course"  # first Plan for a slug wins
    entry = CatalogueEntry(catalogue_listing("docker"), course("docker"))
    assert is_listed(entry, plans)
    assert not is_listed(CatalogueEntry(catalogue_listing("docker", for_sale=False), course("docker")), plans)
    assert not is_listed(CatalogueEntry(catalogue_listing("docker"), course("docker", status="review")), plans)
    assert not is_listed(entry, {})


async def test_public_catalogue_lists_only_listed_courses_with_public_fields(service: CatalogueService) -> None:
    items = await service.catalogue()
    assert [i["slug"] for i in items] == ["docker"]
    [docker] = items
    assert set(docker) == PUBLIC_FIELDS
    assert (docker["plan_id"], docker["price"], docker["currency"]) == ("docker-course", "49.00", "USD")
    assert (docker["lesson_count"], docker["duration_minutes"], docker["level"]) == (2, 20, "beginner")
    assert docker["thumbnail"] == {"path": "thumbs/promo.png", "alt_text": "docker course cover"}
    assert docker["summary"] == "Getting started with docker."


async def test_unlisting_takes_effect_on_the_next_request(
    service: CatalogueService, store: InMemoryCatalogueStore
) -> None:
    store.put_listing(catalogue_listing("git"))  # Admin marks Git for sale
    assert [i["slug"] for i in await service.catalogue()] == ["docker", "git"]
    store.put_course(course("docker", title="Docker", status="draft"))  # Admin unpublishes Docker
    assert [i["slug"] for i in await service.catalogue()] == ["git"]


def test_custom_courses_cannot_be_for_sale_or_ownerless() -> None:
    with pytest.raises(ValueError):
        CourseListing(slug="x", kind="custom", owner_user_id=ALICE, for_sale=True)
    with pytest.raises(ValueError):
        CourseListing(slug="x", kind="custom")
    with pytest.raises(ValueError):
        CourseListing(slug="x", kind="catalogue", owner_user_id=ALICE)


# ------------------------------------------------------------------ summary fields


def test_summary_is_cut_to_300_characters_at_a_word() -> None:
    text = "word " * 100
    cut = truncate_summary(text)
    assert len(cut) <= SUMMARY_MAX and cut.endswith("\u2026") and not cut.endswith(" \u2026")
    assert course_summary_text(course_json("a", summary="  Short   and sweet ")) == "Short and sweet"
    assert course_summary_text({"learning_outcomes": [{"description": "A"}, {"description": "B"}]}) == "A; B"


def test_duration_rounds_half_up_and_ignores_bad_values() -> None:
    assert course_duration_minutes(course_json("a", lessons=3, minutes=7.5)) == 23  # 22.5 -> 23
    assert course_duration_minutes(course_json("a", minutes=True)) == 0
    assert course_duration_minutes({}) == 0


def test_thumbnail_needs_alt_text_and_stays_inside_the_course() -> None:
    data = course_json("a")
    data["promo_thumbnail"] = {"key": "courses/other/thumbs/x.png", "alt_text": "Other"}
    data["seasons"][0]["thumbnail"] = {"key": "thumbs/s01.png", "alt_text": "  "}
    data["seasons"][0]["lessons"][0]["assets"]["thumbnail"] = {"key": "thumbs/l1.png", "alt_text": "Lesson one"}
    assert course_thumbnail("a", data) == {"path": "thumbs/l1.png", "alt_text": "Lesson one"}
    assert course_thumbnail("a", {"promo_thumbnail": {"key": "../x.png", "alt_text": "x"}}) is None


# ------------------------------------------------------------------ my courses


async def test_no_entitlements_lists_only_own_custom_courses(service: CatalogueService) -> None:
    mine = await service.my_courses(ALICE, [])
    assert mine.slugs == ["alice-py"]  # drafts included: it is the owner's course
    assert all(set(c) == MY_COURSE_FIELDS for c in mine.body()["courses"])
    assert mine.body()["courses"][0]["kind"] == "custom"
    assert (await service.my_courses(BOB, [])).slugs == ["bob-go"]


async def test_course_entitlement_lists_course_even_when_unlisted(service: CatalogueService) -> None:
    mine = await service.my_courses(ALICE, [ent(Scope.course("git")), ent(Scope.course("k8s"))])
    assert mine.slugs == ["alice-py", "git", "k8s"]  # Git not for sale, Kubernetes unpublished (Req 10.5)


async def test_all_catalogue_covers_every_catalogue_course_but_no_custom_course(service: CatalogueService) -> None:
    mine = await service.my_courses(ALICE, [ent(Scope.all_catalogue())])
    assert set(mine.slugs) == {"docker", "git", "k8s", "linux", "rust", "alice-py"}
    assert "bob-go" not in mine.slugs


async def test_entitlement_for_another_users_custom_slug_does_not_reveal_it(service: CatalogueService) -> None:
    mine = await service.my_courses(ALICE, [ent(Scope.course("bob-go"))])
    assert mine.slugs == ["alice-py"]


async def test_expired_or_revoked_entitlements_drop_the_course(service: CatalogueService) -> None:
    ents = [ent(Scope.course("git"), until=T0), ent(Scope.course("k8s"), status="revoked")]
    assert (await service.my_courses(ALICE, ents)).slugs == ["alice-py"]
    # Another active Entitlement still covering the course keeps it (Req 10.6).
    ents.append(ent(Scope.all_catalogue(), until=T0 + timedelta(hours=1)))
    assert "git" in (await service.my_courses(ALICE, ents)).slugs


# ------------------------------------------------------------------ Preview_Lessons


async def test_previews_of_listed_courses_the_user_does_not_have(service: CatalogueService) -> None:
    body = (await service.my_courses(ALICE, [])).body()
    assert body["previews"] == [  # s09e09 absent
        {
            "slug": "docker",
            "title": "Docker",
            "lesson_ids": ["s01e01"],
            "lessons": [{"id": "s01e01", "title": "Lesson 1"}],  # luim task 5.7 (Req 13.6)
        }
    ]
    have = (await service.my_courses(ALICE, [ent(Scope.course("docker"))])).body()
    assert have["previews"] == []


def test_preview_assets_are_the_lessons_video_and_captions() -> None:
    entry = CatalogueEntry(catalogue_listing("docker", previews=("s01e01",)), course("docker"))
    assert preview_lesson_ids(entry) == ("s01e01",)
    assets = preview_assets(entry)
    assert {"videos/s01e01.mp4", "videos/s01e01.vtt", "captions/s01e01.vtt"} <= assets
    assert "videos/s01e02.mp4" not in assets and "videos/s01e01.edl.json" not in assets
    catalogue = ConfigCatalogue({"docker": "docker-course"}, previews={"docker": assets})
    assert catalogue.is_preview("docker", "videos/s01e01.mp4")
    assert not catalogue.is_preview("docker", "videos/s01e02.mp4") and not catalogue.is_preview("git", "x")
    custom = CatalogueEntry(CourseListing.custom("alice-py", ALICE), course("alice-py"))
    assert preview_lesson_ids(custom) == ()


def test_config_catalogue_uses_the_same_plan_choice() -> None:
    catalogue = ConfigCatalogue.from_config(PLAN_ENTRIES)
    assert catalogue.plan_ref("docker") == "docker-course" and catalogue.plan_ref("linux") is None
    assert not catalogue.is_preview("docker", "videos/s01e01.mp4")  # fail closed without previews


# ------------------------------------------------------------------ custom courses


async def test_register_custom_course_sets_the_owner_and_is_idempotent(
    service: CatalogueService, store: InMemoryCatalogueStore
) -> None:
    listing = await service.register_custom_course("alice-rust", uuid.UUID(ALICE))
    assert (listing.kind, listing.owner_user_id, listing.for_sale) == ("custom", ALICE, False)
    assert await service.register_custom_course("alice-rust", ALICE) == listing
    store.put_course(course("alice-rust", status="generating"))
    assert "alice-rust" in (await service.my_courses(ALICE, [])).slugs
    assert "alice-rust" not in (await service.my_courses(BOB, [])).slugs
    assert "alice-rust" not in [i["slug"] for i in await service.catalogue()]


@pytest.mark.parametrize("slug", ["alice-py", "docker", "orphan"])
async def test_register_refuses_taken_slugs(service: CatalogueService, store: InMemoryCatalogueStore, slug: str) -> None:
    store.put_course(course("orphan"))  # a course row without a listing
    with pytest.raises(ListingConflict):
        await service.register_custom_course(slug, BOB)


async def test_register_rejects_bad_input(service: CatalogueService) -> None:
    with pytest.raises(ValueError):
        await service.register_custom_course("../x", ALICE)
    with pytest.raises(ValueError):
        await service.register_custom_course("ok", "not-a-uuid")
