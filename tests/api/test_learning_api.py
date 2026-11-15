"""Learning, search and notifications routes (luim task 5.8; design Parts D and E).

Over the app of ``tests/api/learning_stack.py``: the in-memory auth stack with the real
Access_Gate (Entitlements from :class:`~tests.api.learning_stack.StackEntitlements`), the
branding world's middleware (body limits, CSRF, default deny), and a real
:class:`~ddi_ai.learning.service.LearningService` over the in-memory learning store, the
Catalogue and course files in a temporary directory.

Covers endpoint shapes, Access_Gate refusals (401 anonymous, 402 without an Entitlement, role
bypass for Authors), ``404 lesson_unavailable``, schema and rule 422s, the per-user write rate
limit, CSRF on Session-cookie writes, the ``tz`` fallback to UTC, ``503 learning_unavailable``
without a configured service, search and notifications.

Requirements: 9.5, 10.1-10.7, 10.11, 12.7, 12.8, 15.1-15.5, 17.1, 17.4, 19.1-19.3, 19.6, 20.5.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from ddi_ai.learning.service import (  # noqa: E402
    RULE_CONTROL_CHARS,
    RULE_NOT_WHOLE_NUMBER,
    RULE_OUT_OF_RANGE,
    RULE_TOO_LONG,
)
from ddi_ai.models.run import GenerationRun  # noqa: E402
from ddi_ai.security.csrf import CSRF_ERROR_CODE  # noqa: E402
from tests.api.learning_stack import (  # noqa: E402
    ICON,
    INTRO,
    KUBE,
    LOCKED,
    LearningWorld,
    build_learning_world,
    plan_id,
)

COURSES = "/api/learning/courses"
STATS = "/api/learning/stats"
GOALS = "/api/learning/goals"
CERTIFICATES = "/api/learning/certificates"
SEARCH = "/api/search/courses"
NOTIFICATIONS = "/api/me/notifications"


def course_url(slug: str) -> str:
    return f"{COURSES}/{slug}"


def completion_url(slug: str, lesson_id: str) -> str:
    return f"{COURSES}/{slug}/lessons/{lesson_id}/completion"


def events_url(slug: str) -> str:
    return f"{COURSES}/{slug}/events"


def saved_url(slug: str) -> str:
    return f"/api/learning/saved/{slug}"


@pytest.fixture
def lw(default_branding_tree: Any, tmp_path: Any) -> Iterator[LearningWorld]:
    w = build_learning_world(default_branding_tree, tmp_path / "storage")
    with w.client:
        yield w


def get(lw: LearningWorld, name: str | None, url: str, **params: Any) -> Any:
    return lw.client.get(url, params=params or None, headers=lw.bearer(name))


def complete(lw: LearningWorld, name: str, slug: str, lesson_id: str, body: Any = None) -> Any:
    if body is None:
        return lw.client.put(completion_url(slug, lesson_id), headers=lw.bearer(name))
    return lw.client.put(completion_url(slug, lesson_id), json=body, headers=lw.bearer(name))


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def iso(lw: LearningWorld) -> str:
    return lw.stack.clock().isoformat()


def field_rules(response: Any) -> set[tuple[str, str]]:
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["error"] == "invalid_input"
    return {(f["name"], f["rule"]) for f in body["fields"]}


# --------------------------------------------------------------------------- #
# Access_Gate
# --------------------------------------------------------------------------- #

ALL_ROUTES: tuple[tuple[str, str, Any], ...] = (
    ("GET", COURSES, None),
    ("GET", course_url(INTRO), None),
    ("PUT", completion_url(INTRO, "s01e01"), {"tz": "UTC"}),
    ("POST", events_url(INTRO), {"kind": "quiz_submitted", "season": 1}),
    ("GET", STATS, None),
    ("PATCH", GOALS, {"weekly_goal": 3}),
    ("PUT", saved_url(INTRO), None),
    ("DELETE", saved_url(INTRO), None),
    ("GET", CERTIFICATES, None),
    ("GET", SEARCH + "?q=docker", None),
    ("GET", NOTIFICATIONS, None),
)


@pytest.mark.parametrize(("method", "url", "body"), ALL_ROUTES)
def test_every_route_needs_sign_in(lw: LearningWorld, method: str, url: str, body: Any) -> None:
    before = lw.records()
    r = lw.client.request(method, url, json=body)
    assert r.status_code == 401, r.text
    assert lw.records() == before


def test_learner_without_an_entitlement_gets_payment_required_and_nothing_is_recorded(lw: LearningWorld) -> None:
    before = lw.records()
    refused = [
        get(lw, "cy", course_url(INTRO)),
        complete(lw, "cy", INTRO, "s01e01", {"tz": "UTC"}),
        lw.client.post(events_url(INTRO), json={"kind": "quiz_submitted", "season": 1}, headers=lw.bearer("cy")),
        get(lw, "ada", course_url(LOCKED)),
        complete(lw, "ada", LOCKED, "s01e01"),
    ]
    for r in refused:
        assert r.status_code == 402, r.text
        assert r.json()["error"] == "payment_required"
    assert lw.records() == before
    # cy's My learning list holds only the course cy owns.
    assert [c["slug"] for c in ok(get(lw, "cy", COURSES))["courses"]] == [KUBE]


def test_authors_and_admins_reach_every_stored_course_by_role(lw: LearningWorld) -> None:
    for name in ("author", "admin"):
        listed = ok(get(lw, name, COURSES))["courses"]
        assert sorted(c["slug"] for c in listed) == sorted([INTRO, KUBE, LOCKED])
        done = ok(complete(lw, name, LOCKED, "s01e01"))
        assert (done["created"], done["progress"]) == (True, 100)
    assert lw.completions_of("author") == {(LOCKED, "s01e01")}


def test_session_cookie_writes_need_the_bound_csrf_token(lw: LearningWorld) -> None:
    before = lw.records()
    for token in (None, lw.csrf_token("bob"), "garbage-token"):
        r = lw.client.put(saved_url(INTRO), headers=lw.cookie_headers("ada", token=token))
        assert r.status_code == 403, r.text
        assert r.json()["error"] == CSRF_ERROR_CODE
    assert lw.records() == before
    r = lw.client.put(saved_url(INTRO), headers=lw.cookie_headers("ada", token=lw.csrf_token("ada")))
    assert ok(r) == {"saved": True}


# --------------------------------------------------------------------------- #
# My learning, completions and events
# --------------------------------------------------------------------------- #


def test_my_learning_list_and_course_progress_shapes(lw: LearningWorld) -> None:
    listed = ok(get(lw, "ada", COURSES))["courses"]
    assert [c["slug"] for c in listed] == [INTRO, KUBE]  # no events yet: title A to Z
    assert listed[0] == {
        "slug": INTRO,
        "title": "Intro to Docker",
        "level": "beginner",
        "hours": None,
        "seasons": 2,
        "icon": ICON,
        "progress": 0,
        "last_event_at": None,
        "saved": False,
        "completed_on": None,
    }
    assert ok(get(lw, "ada", course_url(INTRO))) == {
        "progress": 0,
        "completed_lesson_ids": [],
        "saved": False,
        "completed_on": None,
    }


def test_lesson_completion_is_recorded_once_for_the_caller(lw: LearningWorld) -> None:
    first_at = iso(lw)
    first = ok(complete(lw, "ada", INTRO, "s01e01", {"tz": "UTC"}))
    assert first == {"completed_at": first_at, "created": True, "progress": 50, "completed_on": None}

    lw.stack.clock.advance(30)
    again = ok(complete(lw, "ada", INTRO, "s01e01", {"tz": "UTC"}))
    assert again == {**first, "created": False}  # Req 15.4: the first time is kept
    lesson_events = [e for e in lw.store.learning_events if e["kind"] == "lesson_completed"]
    assert len(lesson_events) == 1
    assert {str(e["user_id"]) for e in lesson_events} == {lw.uid("ada")}  # Req 15.5: the Subject's id

    last = ok(complete(lw, "ada", INTRO, "s01e02"))  # no body: UTC
    assert (last["created"], last["progress"], last["completed_on"]) == (True, 100, "2026-03-02")
    assert ok(get(lw, "ada", course_url(INTRO))) == {
        "progress": 100,
        "completed_lesson_ids": ["s01e01", "s01e02"],
        "saved": False,
        "completed_on": "2026-03-02",
    }
    # The course with a Learning_Event now comes first (Req 9.5, 12.11).
    listed = ok(get(lw, "ada", COURSES))["courses"]
    assert [(c["slug"], c["progress"]) for c in listed] == [(INTRO, 100), (KUBE, 0)]
    assert listed[0]["last_event_at"] == last["completed_at"]
    assert lw.completions_of("bob") == set()  # nothing for anyone else


def test_unknown_lessons_labs_and_quizzes_are_lesson_unavailable(lw: LearningWorld) -> None:
    before = lw.records()
    for r in (
        complete(lw, "ada", INTRO, "s09e09"),
        complete(lw, "ada", KUBE, "s01e02"),  # exists in another course only
        lw.client.post(events_url(INTRO), json={"kind": "lab_passed", "lesson_id": "s01e01"}, headers=lw.bearer("ada")),
        lw.client.post(events_url(INTRO), json={"kind": "quiz_submitted", "season": 2}, headers=lw.bearer("ada")),
    ):
        assert r.status_code == 404, r.text
        assert r.json()["error"] == "lesson_unavailable"
    assert lw.records() == before


def test_lab_and_quiz_events_are_recorded_at_the_server_time(lw: LearningWorld) -> None:
    at = iso(lw)
    lab = lw.client.post(events_url(INTRO), json={"kind": "lab_passed", "lesson_id": "s01e02"}, headers=lw.bearer("ada"))
    assert ok(lab, 201) == {"occurred_at": at}
    quiz = lw.client.post(events_url(INTRO), json={"kind": "quiz_submitted", "season": 1}, headers=lw.bearer("ada"))
    assert ok(quiz, 201) == {"occurred_at": at}
    assert [(e["kind"], e["lesson_id"], e["season"]) for e in lw.store.learning_events] == [
        ("lab_passed", "s01e02", 1),
        ("quiz_submitted", None, 1),
    ]

    before = lw.records()
    for body in (
        {"kind": "lesson_completed", "lesson_id": "s01e01"},  # only the two client-reported kinds
        {"kind": "quiz_submitted", "season": "1"},  # JSON integers only
        {"kind": "quiz_submitted", "season": 1, "occurred_at": "2020-01-01T00:00:00Z"},  # no extra fields
    ):
        r = lw.client.post(events_url(INTRO), json=body, headers=lw.bearer("ada"))
        assert r.status_code == 422, r.text
        assert r.json()["error"] == "invalid_input"
    assert lw.records() == before


# --------------------------------------------------------------------------- #
# Stats, goals, Saved_List and Certificates
# --------------------------------------------------------------------------- #


def test_stats_defaults_and_goals_round_trip(lw: LearningWorld) -> None:
    stats = ok(get(lw, "ada", STATS))
    assert set(stats) == {"streak", "courses_total", "courses_completed", "week"}
    assert (stats["streak"], stats["courses_total"], stats["courses_completed"]) == (0, 2, 0)
    week = stats["week"]
    assert (week["days"], week["goal"], week["milestone_source"]) == (0, 7, "default")
    assert isinstance(week["milestone_text"], str) and week["milestone_text"]

    goals = {"weekly_goal": 3, "milestone_text": "  Ship the capstone "}
    saved = lw.client.patch(GOALS, json=goals, headers=lw.bearer("ada"))
    assert ok(saved) == {"weekly_goal": 3, "milestone_text": "Ship the capstone"}
    ok(complete(lw, "ada", KUBE, "s01e01"))
    stats = ok(get(lw, "ada", STATS))
    assert (stats["streak"], stats["courses_completed"]) == (1, 1)
    assert stats["week"] == {"days": 1, "goal": 3, "milestone_text": "Ship the capstone", "milestone_source": "user"}

    # Only the field sent changes.
    assert ok(lw.client.patch(GOALS, json={"weekly_goal": 5}, headers=lw.bearer("ada"))) == {
        "weekly_goal": 5,
        "milestone_text": "Ship the capstone",
    }
    # Another user's goals are their own.
    assert ok(get(lw, "bob", STATS))["week"]["goal"] == 7


def test_invalid_goals_change_nothing(lw: LearningWorld) -> None:
    assert ok(lw.client.patch(GOALS, json={"weekly_goal": 3, "milestone_text": "Mine"}, headers=lw.bearer("ada")))
    before = lw.records()
    cases: list[tuple[dict[str, Any], set[tuple[str, str]]]] = [
        ({"weekly_goal": 0}, {("weekly_goal", RULE_OUT_OF_RANGE)}),
        ({"weekly_goal": 8}, {("weekly_goal", RULE_OUT_OF_RANGE)}),
        ({"weekly_goal": None}, {("weekly_goal", RULE_NOT_WHOLE_NUMBER)}),
        ({"weekly_goal": "3"}, {("weekly_goal", "int_type")}),  # schema: JSON integers only
        ({"weekly_goal": 2.5}, {("weekly_goal", "int_type")}),
        ({"milestone_text": "a\u0007b"}, {("milestone_text", RULE_CONTROL_CHARS)}),
        ({"weekly_goal": 5, "milestone_text": "x" * 121}, {("milestone_text", RULE_TOO_LONG)}),
        (
            {"weekly_goal": 0, "milestone_text": "x" * 121},
            {("weekly_goal", RULE_OUT_OF_RANGE), ("milestone_text", RULE_TOO_LONG)},
        ),
    ]
    for body, expected in cases:
        r = lw.client.patch(GOALS, json=body, headers=lw.bearer("ada"))
        assert expected <= field_rules(r), (body, r.text)
    assert lw.records() == before
    week = ok(get(lw, "ada", STATS))["week"]
    assert (week["goal"], week["milestone_text"]) == (3, "Mine")


def test_saved_list_is_idempotent_and_needs_a_visible_course(lw: LearningWorld) -> None:
    for _ in range(2):
        assert ok(lw.client.put(saved_url(INTRO), headers=lw.bearer("ada"))) == {"saved": True}
    assert [c["saved"] for c in ok(get(lw, "ada", COURSES))["courses"]] == [True, False]
    assert ok(get(lw, "ada", course_url(INTRO)))["saved"] is True
    # A Catalogue course the caller does not own is visible, so it can be saved (Req 12.7).
    assert ok(lw.client.put(saved_url(LOCKED), headers=lw.bearer("ada"))) == {"saved": True}

    before = lw.records()
    for slug in ("no-such-course", "Not_A_Slug"):
        r = lw.client.put(saved_url(slug), headers=lw.bearer("ada"))
        assert r.status_code in (404, 422), r.text
    assert lw.records() == before

    for _ in range(2):
        assert ok(lw.client.delete(saved_url(INTRO), headers=lw.bearer("ada"))) == {"saved": False}
    assert [c["saved"] for c in ok(get(lw, "ada", COURSES))["courses"]] == [False, False]


def test_certificates_show_completed_courses_with_org_branding_and_display_name(lw: LearningWorld) -> None:
    r = lw.client.put("/api/me/display-name", json={"display_name": "Ada Lovelace"}, headers=lw.bearer("ada"))
    assert r.status_code == 200, r.text
    assert ok(get(lw, "ada", CERTIFICATES))["certificates"] == []

    ok(complete(lw, "ada", KUBE, "s01e01", {"tz": "UTC"}))
    ok(complete(lw, "ada", INTRO, "s01e01", {"tz": "UTC"}))  # 50 %: no Certificate
    body = ok(get(lw, "ada", CERTIFICATES))
    assert body["certificates"] == [{"course_slug": KUBE, "title": "Kubernetes basics", "completed_on": "2026-03-02"}]
    assert body["display_name"] == "Ada Lovelace"
    public = lw.client.get("/api/branding/public").json()["fields"]
    assert set(body["branding"]) == {"product_name", "wordmark_dot", "tagline"}
    assert body["branding"]["product_name"] == public["product_name"]
    assert body["branding"]["wordmark_dot"] == public["wordmark_dot"]
    assert ok(get(lw, "bob", CERTIFICATES))["certificates"] == []


# --------------------------------------------------------------------------- #
# Time zone, rate limit, missing service
# --------------------------------------------------------------------------- #


def test_completion_dates_use_the_callers_zone_and_unknown_zones_mean_utc(lw: LearningWorld) -> None:
    # 2026-03-02 09:00 UTC is 22:00 on 1 March in Pago Pago (UTC-11, no daylight saving).
    cases = (
        ("ada", {"tz": "Pacific/Pago_Pago"}, "2026-03-01"),
        ("bob", {"tz": "Not/AZone"}, "2026-03-02"),
        ("cy", {"tz": ""}, "2026-03-02"),
        ("author", None, "2026-03-02"),
    )
    for name, body, day in cases:
        done = ok(complete(lw, name, KUBE, "s01e01", body))
        assert (done["progress"], done["completed_on"]) == (100, day), name

    utc = ok(get(lw, "bob", STATS, tz="UTC"))
    assert ok(get(lw, "bob", STATS, tz="Not/AZone")) == utc
    assert ok(get(lw, "bob", STATS)) == utc
    assert ok(get(lw, "bob", COURSES, tz="Mars/Olympus_Mons"))["courses"]
    assert get(lw, "bob", STATS, tz="x" * 257).status_code == 422  # bounded before it is resolved


def test_learning_writes_are_rate_limited_per_user(default_branding_tree: Any, tmp_path: Any) -> None:
    w = build_learning_world(default_branding_tree, tmp_path / "storage", write_limit_per_minute=2)
    with w.client:
        assert ok(w.client.put(saved_url(INTRO), headers=w.bearer("ada"))) == {"saved": True}
        assert ok(w.client.patch(GOALS, json={"weekly_goal": 4}, headers=w.bearer("ada")))["weekly_goal"] == 4
        before = w.records()

        limited = complete(w, "ada", KUBE, "s01e01")
        assert limited.status_code == 429, limited.text
        assert limited.json()["error"] == "too_many_requests"
        assert int(limited.headers["retry-after"]) >= 1
        assert w.records() == before  # nothing recorded

        # Reads are not limited, and the bucket is per user.
        assert ok(get(w, "ada", STATS))["week"]["goal"] == 4
        assert ok(w.client.put(saved_url(INTRO), headers=w.bearer("bob"))) == {"saved": True}

        w.stack.clock.advance(61)
        assert ok(complete(w, "ada", KUBE, "s01e01"))["created"] is True


@pytest.mark.parametrize(("method", "url", "body"), [r for r in ALL_ROUTES if r[1] != NOTIFICATIONS])
def test_routes_answer_503_without_a_learning_service(
    default_branding_tree: Any, tmp_path: Any, method: str, url: str, body: Any
) -> None:
    w = build_learning_world(default_branding_tree, tmp_path / "storage", with_learning_service=False)
    with w.client:
        r = w.client.request(method, url, json=body, headers=w.bearer("ada"))
        assert r.status_code == 503, r.text
        assert r.json()["error"] == "learning_unavailable"
        assert r.headers["cache-control"] == "no-store"
        assert w.records() == (dict(), [], dict(), dict(), dict())


# --------------------------------------------------------------------------- #
# Search and notifications
# --------------------------------------------------------------------------- #


def search(lw: LearningWorld, name: str, q: str) -> dict[str, Any]:
    return ok(get(lw, name, SEARCH, q=q))


def test_search_lists_my_courses_then_catalogue_courses(lw: LearningWorld) -> None:
    found = search(lw, "ada", "docker")
    assert found["query"] == "docker"
    assert [c["slug"] for c in found["mine"]] == [INTRO]
    assert found["mine"][0]["progress"] == 0 and found["mine"][0]["saved"] is False
    assert found["catalogue"] == []

    # Subject match, case-insensitive; a Catalogue course the caller does not own carries its Plan.
    found = search(lw, "ada", "TERRAFORM")
    assert found["mine"] == []
    [entry] = found["catalogue"]
    assert (entry["slug"], entry["plan_id"], entry["price"], entry["currency"]) == (LOCKED, plan_id(LOCKED), "19.00", "USD")
    assert entry["saved"] is False

    other = search(lw, "cy", "docker")
    assert other["mine"] == [] and [c["slug"] for c in other["catalogue"]] == [INTRO]


def test_search_trims_and_cuts_the_query(lw: LearningWorld) -> None:
    assert search(lw, "ada", "   ") == {"query": "", "mine": [], "catalogue": []}
    assert search(lw, "ada", "  kube  ")["query"] == "kube"
    long = search(lw, "ada", "k" * 300)
    assert long["query"] == "k" * 200
    assert long["mine"] == [] and long["catalogue"] == []


def add_run(lw: LearningWorld, owner: str, status: str, changed_ago: timedelta) -> str:
    changed = lw.stack.clock() - changed_ago
    run = GenerationRun(
        id=uuid.uuid4(),
        program_name="Docker",
        params={"owner_id": owner},
        status=status,  # type: ignore[arg-type]
        created_at=changed - timedelta(minutes=2),
        started_at=changed - timedelta(minutes=1),
        finished_at=changed if status in ("completed", "failed") else None,
        updated_at=changed,
    )
    lw.state_manager.save(run, {})
    return str(run.id)


def test_notifications_list_the_callers_recent_finished_runs(lw: LearningWorld) -> None:
    ada = lw.uid("ada")
    newest = add_run(lw, ada, "failed", timedelta(minutes=5))
    older = add_run(lw, ada, "completed", timedelta(hours=2))
    add_run(lw, ada, "running", timedelta(minutes=1))  # not a notifiable status
    add_run(lw, ada, "completed", timedelta(hours=169))  # outside the 168 h window
    add_run(lw, lw.uid("bob"), "completed", timedelta(minutes=3))  # someone else's run

    body = ok(get(lw, "ada", NOTIFICATIONS))
    now = lw.stack.clock()
    assert body == {
        "runs": [
            {"id": newest, "status": "failed", "changed_at": (now - timedelta(minutes=5)).isoformat()},
            {"id": older, "status": "completed", "changed_at": (now - timedelta(hours=2)).isoformat()},
        ]
    }
    assert ok(get(lw, "cy", NOTIFICATIONS)) == {"runs": []}
