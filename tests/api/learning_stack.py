"""Learning, search and notifications API test app (not collected: no ``test_`` prefix).

:func:`build_learning_world` builds the app of ``tests/api/branding_stack.py`` (auth, ``me`` and
branding routers, the real Access_Gate, body limits, CSRF and default deny) with the learning
and search routers added, and presets ``app.state.learning_service`` to a real
:class:`~ddi_ai.learning.service.LearningService` over:

* an :class:`~ddi_ai.learning.store.InMemoryLearningStore` on the stack's clock;
* a :class:`~ddi_ai.learning.catalog.LearningCatalog` over a
  :class:`~ddi_ai.billing.catalogue.CatalogueService` (an
  :class:`~ddi_ai.billing.catalogue.InMemoryCatalogueStore` and one per-course Plan for each
  course) and the world's :class:`~ddi_ai.storage.files.LocalFileStorage`, where each
  course's ``courses/<slug>/spec/course.json`` is written;
* the stack's Envelope (``profile`` data key), the world's Branding_Service and its
  Display_Name store.

The Gate reads Entitlements from :class:`StackEntitlements`: ``ada`` and ``bob`` own
:data:`INTRO` and :data:`KUBE`, ``cy`` owns :data:`KUBE` only, and nobody owns :data:`LOCKED`.
All three courses are published and listed in the Catalogue. ``author`` and ``admin`` reach
every stored course by role.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from ddi_ai.access.model import Entitlement, Scope
from ddi_ai.api.routers import learning as learning_routes
from ddi_ai.api.routers import search as search_routes
from ddi_ai.billing.catalogue import CatalogueService, CourseListing, CourseRecord, InMemoryCatalogueStore
from ddi_ai.billing.plans import Plan
from ddi_ai.learning.catalog import LearningCatalog, course_key
from ddi_ai.learning.service import LearningService
from ddi_ai.learning.store import InMemoryLearningStore
from ddi_ai.orchestrator.state_manager import InMemoryStateManager
from tests.api.auth_stack import AuthStack
from tests.api.branding_stack import BrandingWorld, base_config, build_branding_world

INTRO = "intro-docker"  # s01e01, s01e02 (s01e02 has a lab); season 1 has a quiz
KUBE = "kube-basics"  # s01e01 only
LOCKED = "locked-course"  # s01e01 only; nobody holds an Entitlement for it
ICON = "✧"

# slug, title, subject (program_name), lesson ids, lessons with a lab
COURSES: tuple[tuple[str, str, str, tuple[str, ...], frozenset[str]], ...] = (
    (INTRO, "Intro to Docker", "Docker", ("s01e01", "s01e02"), frozenset({"s01e02"})),
    (KUBE, "Kubernetes basics", "Kubernetes", ("s01e01",), frozenset()),
    (LOCKED, "Locked course", "Terraform", ("s01e01",), frozenset()),
)
GRANTS: dict[str, tuple[str, ...]] = {"ada": (INTRO, KUBE), "bob": (INTRO, KUBE), "cy": (KUBE,)}


def plan_id(slug: str) -> str:
    return f"plan-{slug}"


def course_doc(slug: str, title: str, program: str, lessons: Iterable[str], labs: frozenset[str]) -> dict[str, Any]:
    return {
        "slug": slug,
        "title": title,
        "program_name": program,
        "seasons": [
            {
                "number": 1,
                "title": "Basics",
                "lessons": [
                    {"id": lid, "title": lid, "assets": {"sandbox_spec": f"sandbox/{lid}.json"} if lid in labs else {}}
                    for lid in lessons
                ],
                "quiz": {"title": "Quiz", "questions": [{"id": "q1"}]},
            }
        ],
        "capstone": {"title": "Capstone", "brief": "Build it"},
    }


class StackEntitlements:
    """Access_Gate ``EntitlementSource``: active, open-ended course Entitlements per user id."""

    def __init__(self) -> None:
        self.by_user: dict[str, set[Entitlement]] = {}

    def grant(self, user_id: object, slug: str) -> None:
        self.by_user.setdefault(str(user_id), set()).add(Entitlement(Scope.course(slug)))

    async def active(self, user_id: str, now: datetime) -> frozenset[Entitlement]:
        return frozenset(self.by_user.get(str(user_id), ()))


@dataclass
class LearningWorld:
    base: BrandingWorld
    store: InMemoryLearningStore
    service: LearningService
    entitlements: StackEntitlements

    # ------------------------------------------------------------ delegation

    @property
    def client(self) -> TestClient:
        return self.base.client

    @property
    def app(self) -> FastAPI:
        return self.base.app

    @property
    def stack(self) -> AuthStack:
        return self.base.stack

    @property
    def state_manager(self) -> InMemoryStateManager:
        return self.base.state_manager

    def uid(self, name: str) -> str:
        return self.base.uid(name)

    def bearer(self, name: str | None) -> dict[str, str]:
        return self.base.bearer(name)

    def csrf_token(self, name: str) -> str:
        return self.base.csrf_token(name)

    def cookie_headers(self, name: str, *, token: str | None) -> dict[str, str]:
        return self.base.cookie_headers(name, token=token)

    # ------------------------------------------------------------ state

    def records(self) -> tuple[Any, ...]:
        """Everything a refused learning request must leave unchanged."""
        s = self.store
        return (
            dict(s.lesson_completions),
            [dict(e) for e in s.learning_events],
            dict(s.saved_courses),
            dict(s.learner_goals),
            dict(s.course_completions_rows),
        )

    def completions_of(self, name: str) -> set[tuple[str, str]]:
        uid = uuid.UUID(self.uid(name))
        return {(slug, lid) for (u, slug, lid) in self.store.lesson_completions if u == uid}


def build_learning_world(
    default_tree: Any,
    storage_root: Path,
    *,
    write_limit_per_minute: int | None = None,
    with_learning_service: bool = True,
) -> LearningWorld:
    """The app and its stores. Use ``with world.client:`` so every request shares one event loop."""
    config = base_config()
    if write_limit_per_minute is not None:
        learning = config.learning.model_copy(update={"write_rate_limit_per_minute": write_limit_per_minute})
        config = config.model_copy(update={"learning": learning})
    base = build_branding_world(
        default_tree, storage_root, config=config, routers=(learning_routes.router, search_routes.router)
    )
    clock = base.stack.clock

    catalogue = InMemoryCatalogueStore()
    plans: list[Plan] = []
    for slug, title, program, lessons, labs in COURSES:
        doc = course_doc(slug, title, program, lessons, labs)
        base.storage.save(course_key(slug), json.dumps(doc).encode("utf-8"))
        catalogue.put_course(CourseRecord(slug, title, "published", "beginner", doc))
        catalogue.put_listing(CourseListing(slug, "catalogue", for_sale=True))
        plans.append(
            Plan(
                id=plan_id(slug), type="course", name=title, price=Decimal("19.00"), price_text="19.00",
                currency="USD", course_slug=slug,
            )
        )

    store = InMemoryLearningStore(clock=clock)
    service = LearningService(
        store,
        LearningCatalog(CatalogueService(catalogue, plans, clock=clock), base.storage, icons={"default": ICON}),
        base.stack.service.envelope,
        branding=base.service,
        display_names=base.display_names,
        clock=clock,
    )
    if with_learning_service:
        setattr(base.app.state, learning_routes.LEARNING_SERVICE_STATE_ATTR, service)

    entitlements = StackEntitlements()
    for name, slugs in GRANTS.items():
        for slug in slugs:
            entitlements.grant(base.users[name], slug)
    base.stack.gate.entitlements = entitlements  # the same Gate object is on app.state.access_gate
    return LearningWorld(base=base, store=store, service=service, entitlements=entitlements)


__all__ = [
    "COURSES",
    "GRANTS",
    "ICON",
    "INTRO",
    "KUBE",
    "LOCKED",
    "LearningWorld",
    "StackEntitlements",
    "build_learning_world",
    "course_doc",
    "plan_id",
]
