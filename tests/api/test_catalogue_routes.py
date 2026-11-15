"""Catalogue routes (paid-access task 10.1): ``GET /api/catalogue`` and ``GET /api/me/courses``.

The app is the auth stack from ``tests/api/auth_stack.py`` (real Access_Gate,
users sign in through the auth routes) plus the catalogue router, a real
CatalogueService over InMemoryCatalogueStore and the Gate reading an
InMemoryEntitlementStore. Requirements: 7.1, 7.8, 10.1-10.6, 11.7.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.access.model import Scope  # noqa: E402
from ddi_ai.access.registry import check_route_policies  # noqa: E402
from ddi_ai.api.routers import ROUTERS  # noqa: E402
from ddi_ai.api.routers import catalogue as catalogue_routes  # noqa: E402
from ddi_ai.billing.catalogue import (  # noqa: E402
    PUBLIC_FIELDS,
    CatalogueService,
    CourseListing,
    CourseRecord,
    InMemoryCatalogueStore,
)
from ddi_ai.billing.entitlements import InMemoryEntitlementStore  # noqa: E402
from ddi_ai.billing.plans import load_plans  # noqa: E402
from tests.api.auth_stack import PASSWORD, AuthStack, build_auth_app, build_auth_stack  # noqa: E402

BASE_URL = "https://testserver"
PLANS = [
    {"id": "docker-course", "type": "course", "name": "Docker", "price": "49.00", "currency": "USD",
     "course_slug": "docker"},
    {"id": "git-course", "type": "course", "name": "Git", "price": "19.00", "currency": "USD", "course_slug": "git"},
]


def course(slug: str, title: str, status: str = "published") -> CourseRecord:
    return CourseRecord(
        slug=slug, title=title, status=status, level="intermediate",
        course_json={
            "seasons": [{"summary": f"All about {title}.", "lessons": [
                {"id": "s01e01", "duration_minutes": 12}, {"id": "s01e02", "duration_minutes": 9},
            ]}],
            "promo_thumbnail": {"key": f"courses/{slug}/thumb.png", "alt_text": f"{title} cover"},
            "secret_notes": "never public",
        },
    )


@dataclass
class World:
    stack: AuthStack
    store: InMemoryCatalogueStore
    entitlements: InMemoryEntitlementStore
    app: FastAPI


def build_world(*, wired: bool = True) -> World:
    stack = build_auth_stack()
    entitlements = InMemoryEntitlementStore(clock=stack.clock)
    stack.gate.entitlements = entitlements
    store = InMemoryCatalogueStore(
        courses=[course("docker", "Docker"), course("git", "Git", status="review"), course("mine", "Mine")],
        listings=[
            CourseListing(slug="docker", kind="catalogue", for_sale=True, preview_lessons=("s01e01",)),
            CourseListing(slug="git", kind="catalogue", for_sale=True),
        ],
    )
    service = CatalogueService(store, load_plans(PLANS)[0], clock=stack.clock)

    def configure(app: FastAPI) -> None:
        app.include_router(catalogue_routes.router)
        if wired:
            app.state.catalogue_service = service

    return World(stack, store, entitlements, build_auth_app(stack, configure=configure))


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.fixture
def client(world: World) -> Iterator[TestClient]:
    with TestClient(world.app, base_url=BASE_URL) as c:
        yield c


def sign_in(client: TestClient, world: World, email: str) -> tuple[uuid.UUID, dict[str, str]]:
    uid = world.stack.add_account(email, "student")
    r = client.post("/api/auth/sign-in", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    client.cookies.clear()  # Bearer only from here on
    return uid, {"Authorization": f"Bearer {r.json()['access_token']}"}


def my_slugs(client: TestClient, headers: dict[str, str]) -> list[str]:
    r = client.get("/api/me/courses", headers=headers)
    assert r.status_code == 200, r.text
    return [c["slug"] for c in r.json()["courses"]]


# ------------------------------------------------------------------ registration


def test_routes_are_in_routers_with_explicit_policies() -> None:
    assert catalogue_routes.router in ROUTERS
    paths = {route.path for route in catalogue_routes.router.routes}  # type: ignore[attr-defined]
    assert paths == {"/api/catalogue", "/api/me/courses"}
    assert check_route_policies(catalogue_routes.router) == []  # exactly one Policy each (Req 7.8)


# ------------------------------------------------------------------ public catalogue


def test_catalogue_is_public_and_shows_only_listed_courses_and_public_fields(client: TestClient) -> None:
    r = client.get("/api/catalogue")
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    [docker] = r.json()["courses"]  # Git is unpublished
    assert set(docker) == PUBLIC_FIELDS
    assert docker["slug"] == "docker" and docker["price"] == "49.00" and docker["currency"] == "USD"
    assert docker["lesson_count"] == 2 and docker["duration_minutes"] == 21
    assert docker["thumbnail"] == {"path": "thumb.png", "alt_text": "Docker cover"}
    assert "never public" not in r.text


def test_publishing_lists_the_course_on_the_next_request(client: TestClient, world: World) -> None:
    world.store.put_course(course("git", "Git"))
    assert [c["slug"] for c in client.get("/api/catalogue").json()["courses"]] == ["docker", "git"]


# ------------------------------------------------------------------ my courses


def test_my_courses_needs_sign_in(client: TestClient) -> None:
    r = client.get("/api/me/courses")
    assert r.status_code == 401
    assert "courses" not in r.json()


def test_my_courses_follows_entitlements_and_ownership(client: TestClient, world: World) -> None:
    alice, alice_h = sign_in(client, world, "alice@example.com")
    bob, bob_h = sign_in(client, world, "bob@example.com")
    world.store.put_listing(CourseListing.custom("mine", alice))

    body = client.get("/api/me/courses", headers=alice_h).json()
    assert [c["slug"] for c in body["courses"]] == ["mine"]
    assert body["previews"] == [
        {
            "slug": "docker",
            "title": "Docker",
            "lesson_ids": ["s01e01"],
            "lessons": [{"id": "s01e01", "title": ""}],  # the fixture lesson has no title
        }
    ]
    assert my_slugs(client, bob_h) == []  # never another user's custom course

    change = world.entitlements.grant(
        alice, Scope.course("git"), source="purchase", source_ref=uuid.uuid4(),
    )
    assert my_slugs(client, alice_h) == ["git", "mine"]  # unpublished but entitled (Req 10.5)

    world.entitlements.revoke(alice, change.after.id)
    assert my_slugs(client, alice_h) == ["mine"]  # gone on the next request (Req 10.6)

    world.entitlements.grant(
        bob, Scope.all_catalogue(), source="subscription", source_ref=uuid.uuid4(),
        valid_until=world.stack.clock() + timedelta(days=30),
    )
    assert my_slugs(client, bob_h) == ["docker", "git"]
    world.stack.clock.advance(31 * 86400)  # past the period end; the old access token has expired too
    r = client.post("/api/auth/sign-in", json={"email": "bob@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    client.cookies.clear()
    assert my_slugs(client, {"Authorization": f"Bearer {r.json()['access_token']}"}) == []


def test_unwired_service_answers_503() -> None:
    world = build_world(wired=False)
    with TestClient(world.app, base_url=BASE_URL) as client:
        r = client.get("/api/catalogue")
        assert r.status_code == 503 and r.json()["error"] == catalogue_routes.UNAVAILABLE_CODE
        _, headers = sign_in(client, world, "carol@example.com")
        assert client.get("/api/me/courses", headers=headers).status_code == 503
