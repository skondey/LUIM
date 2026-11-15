"""Property test: recommendation facts come from the catalogue (luim-advisor-and-course-creation task 10.5).

**Validates: Requirements 4.3**

For any listed course that ``recommend`` returns, the lesson count and the total minutes stated in
its reason equal the values computed from its course JSON by ``course_lesson_count`` and
``course_duration_minutes``. A fact that the course JSON does not hold is absent from the reason:
no lesson sentence when the course has no lessons, and no length sentence when no lesson records a
duration.

The catalogue entries reuse the course builder of ``tests/advisor/test_recommend_property.py``
(task 10.4). That builder validates each document with the ``Course`` model, and a valid document
always holds lessons and durations. The absent-fact cases therefore remove the durations or the
lessons from a validated document after it is built. ``recommend`` reads the catalogue JSON
without validating it, so such documents reach the scoring code.
"""

# Feature: luim-advisor-and-course-creation, Property 7: Recommendation facts come from the catalogue

from __future__ import annotations

from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.advisor.brief import GOAL_MAX, REASON_MAX, TOPIC_MAX, CourseBrief
from ddi_ai.advisor.recommend import recommend
from ddi_ai.billing.catalogue import (
    CatalogueEntry,
    CourseListing,
    CourseRecord,
    course_duration_minutes,
    course_lesson_count,
)
from tests.advisor.test_recommend_property import TITLE_MAX, _SLUG, _course_document, _text

MAX_CATALOGUE = 8
# "full" keeps the validated document. "no_durations" keeps the lessons but drops every
# duration_minutes key, so the minutes fact is absent. "no_lessons" empties every season, so both
# facts are absent.
SHAPES: tuple[str, ...] = ("full", "no_durations", "no_lessons")


def _lessons_of(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [lesson for season in document["seasons"] for lesson in season["lessons"]]


@st.composite
def _listed_entry(draw: st.DrawFn, slug: str) -> CatalogueEntry:
    """A listed catalogue entry whose course JSON is either valid or lacks the lesson or minute facts."""
    title = draw(_text(TITLE_MAX))
    program_name = draw(_text(TITLE_MAX))
    season_count = draw(st.integers(min_value=7, max_value=11))
    lessons_per_season = draw(st.integers(min_value=4, max_value=8))
    minutes = draw(st.integers(min_value=5, max_value=15))
    document: dict[str, Any] = _course_document(
        slug, title, program_name, season_count, lessons_per_season, minutes
    )
    shape = draw(st.sampled_from(SHAPES))
    if shape == "no_durations":
        for lesson in _lessons_of(document):
            del lesson["duration_minutes"]
    elif shape == "no_lessons":
        for season in document["seasons"]:
            season["lessons"] = []
    return CatalogueEntry(
        CourseListing(slug=slug, kind="catalogue", for_sale=True),
        CourseRecord(slug=slug, title=title, status="published", level="beginner", course_json=document),
    )


@st.composite
def _brief(draw: st.DrawFn) -> CourseBrief:
    """A brief with a non-empty Learning_Topic, so that the recommendation step runs."""
    topic = draw(_text(TOPIC_MAX))
    reason = draw(st.one_of(st.none(), _text(REASON_MAX)))
    goal = draw(st.one_of(st.none(), _text(GOAL_MAX)))
    return CourseBrief(learning_topic=topic, learning_reason=reason, professional_goal=goal)


@st.composite
def _scenario(draw: st.DrawFn) -> tuple[CourseBrief, list[CatalogueEntry]]:
    brief = draw(_brief())
    slugs = draw(st.lists(_SLUG, min_size=1, max_size=MAX_CATALOGUE, unique=True))
    entries = [draw(_listed_entry(slug)) for slug in slugs]
    return brief, entries


def _lesson_sentence(count: int) -> str:
    """The lesson sentence the reason template writes for ``count`` lessons (singular for one)."""
    noun = "lesson" if count == 1 else "lessons"
    return f"It has {count} {noun}."


@settings(max_examples=100, deadline=None)
@given(scenario=_scenario())
def test_recommendation_facts_come_from_catalogue(scenario: tuple[CourseBrief, list[CatalogueEntry]]) -> None:
    brief, entries = scenario
    by_slug = {entry.slug: entry for entry in entries}

    for rec in recommend(brief, entries):
        data = by_slug[rec.slug].course.course_json
        lesson_count = course_lesson_count(data)
        minutes = course_duration_minutes(data)

        # The lesson count appears in the reason and on the Recommendation exactly when the course holds lessons.
        if lesson_count > 0:
            assert rec.lessons == lesson_count
            assert _lesson_sentence(lesson_count) in rec.reason
        else:
            assert rec.lessons is None
            assert "It has" not in rec.reason

        # The total minutes appear in the reason and on the Recommendation exactly when the course records a duration.
        if minutes > 0:
            assert rec.minutes == minutes
            assert f"Total length: {minutes} minutes." in rec.reason
        else:
            assert rec.minutes is None
            assert "Total length" not in rec.reason
