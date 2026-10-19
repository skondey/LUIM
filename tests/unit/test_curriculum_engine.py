"""Unit + property tests for the deterministic curriculum engine (task 7.1, Req 3.1-3.3, 3.5)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.agents.research_models import Concept, TopicMap
from ddi_ai.curriculum.engine import (
    CurriculumConstraints,
    CurriculumEngine,
    CurriculumError,
    CurriculumPlan,
)
from ddi_ai.models.course import Course

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"
CREATED = datetime(2025, 1, 15, 10, 5, tzinfo=UTC)
OUT_OF_SCOPE = {"kubernetes-deployments", "helm-charts"}


@pytest.fixture(scope="module")
def docker_map() -> TopicMap:
    return TopicMap.from_json(FIXTURE.read_bytes())


@pytest.fixture(scope="module")
def docker_plan(docker_map: TopicMap) -> CurriculumPlan:
    return CurriculumEngine().generate_curriculum(docker_map)


def make_map(
    categories: list[str],
    concepts: list[tuple[str, str, str, str, list[str]]],
    *,
    name: str = "Test Subject",
    domain: str = "other",
) -> TopicMap:
    """concepts: (id, name, category, difficulty, prerequisites)."""
    return TopicMap(
        program_name=name,
        resolved_name=name,
        domain=domain,
        categories=categories,
        concepts=[
            Concept(id=cid, name=cname, category=cat, difficulty=diff, prerequisites=pre)
            for cid, cname, cat, diff, pre in concepts
        ],
        created_at=CREATED,
    )


def assert_structure(plan: CurriculumPlan) -> None:
    course = plan.course
    assert Course.from_json(course.to_json()) == course  # validators pass on a round trip
    assert 8 <= course.total_seasons <= 12
    assert course.capstone.season_number == len(course.seasons) + 1
    for season in course.seasons:
        assert 4 <= len(season.lessons) <= 8
        for lesson in season.lessons:
            assert 5 <= lesson.duration_minutes <= 15


def assert_prerequisite_order(plan: CurriculumPlan, topic_map: TopicMap) -> None:
    order = {lesson.id: i for i, lesson in enumerate(plan.course.lessons)}
    for lesson in plan.course.lessons:
        for prereq in lesson.prerequisites:
            assert order[prereq] < order[lesson.id], (lesson.id, prereq)
    first = {cid: order[ids[0]] for cid, ids in plan.concept_to_lessons.items()}
    for concept in topic_map.concepts:
        if concept.id not in first:
            continue
        for p in concept.prerequisites:
            if p in first:
                assert first[p] < first[concept.id], (p, concept.id)


# ------------------------------------------------------------------ fixture


def test_fixture_is_a_valid_topic_map(docker_map: TopicMap) -> None:
    assert docker_map.resolved_name == "Docker"
    assert len(docker_map.concepts) >= 30
    assert {c.id for c in docker_map.concepts if c.out_of_scope} == OUT_OF_SCOPE
    assert all(c.suggested_home == "Kubernetes" for c in docker_map.concepts if c.out_of_scope)


# ---------------------------------------------------------------- structure


def test_docker_course_is_valid_and_ordered(docker_map: TopicMap, docker_plan: CurriculumPlan) -> None:
    assert_structure(docker_plan)
    assert_prerequisite_order(docker_plan, docker_map)
    course = docker_plan.course
    assert course.slug == "docker"
    assert course.title == "Docker: Complete Course"
    assert course.status == "planning"
    assert course.capstone.title == "Capstone: Docker"
    assert course.lessons[0].type == "intro"


def test_docker_seasons_follow_categories(docker_map: TopicMap, docker_plan: CurriculumPlan) -> None:
    # Every category has 4-5 in-scope concepts, so each becomes one season.
    assert [s.title for s in docker_plan.course.seasons] == docker_map.categories
    assert docker_plan.course.total_seasons == 10
    pods = docker_plan.concept_to_lessons["kubernetes-pods"][0]
    orchestration = next(s for s in docker_plan.course.seasons if s.title == "Orchestration")
    assert pods in [lesson.id for lesson in orchestration.lessons]


def test_out_of_scope_excluded_by_default(docker_map: TopicMap, docker_plan: CurriculumPlan) -> None:
    assert {x.id for x in docker_plan.excluded} == OUT_OF_SCOPE
    assert all(x.suggested_home == "Kubernetes" for x in docker_plan.excluded)
    assert not OUT_OF_SCOPE & set(docker_plan.concept_to_lessons)

    plan = CurriculumEngine().generate_curriculum(
        docker_map, CurriculumConstraints(include_out_of_scope=True)
    )
    assert plan.excluded == []
    assert OUT_OF_SCOPE <= set(plan.concept_to_lessons)
    assert_structure(plan)
    assert_prerequisite_order(plan, docker_map)


def test_deterministic(docker_map: TopicMap) -> None:
    a = CurriculumEngine().generate_curriculum(docker_map).to_json()
    b = CurriculumEngine().generate_curriculum(docker_map).to_json()
    assert a == b


@pytest.mark.parametrize("hours", [2.0, 6.5, 10.0, 100.0])
def test_target_hours_scaling_stays_in_bounds(docker_map: TopicMap, hours: float) -> None:
    plan = CurriculumEngine().generate_curriculum(
        docker_map, CurriculumConstraints(target_total_hours=hours)
    )
    assert_structure(plan)
    n = len(plan.course.lessons)
    target = round(hours * 60)
    if 5 * n <= target <= 15 * n:
        assert plan.course.total_minutes == target
    else:
        assert plan.course.total_minutes == (5 * n if target < 5 * n else 15 * n)
        assert any("not reachable" in note for note in plan.notes)


# ------------------------------------------------------------- small maps


def _chain(n: int, categories: list[str]) -> list[tuple[str, str, str, str, list[str]]]:
    per = -(-n // len(categories))
    return [
        (f"c{i:02d}", f"Concept {i}", categories[i // per], "beginner", [f"c{i - 1:02d}"] if i else [])
        for i in range(n)
    ]


def test_too_small_map_raises() -> None:
    topic_map = make_map(["A", "B"], _chain(6, ["A", "B"]))
    with pytest.raises(CurriculumError, match="deeper topic map"):
        CurriculumEngine().generate_curriculum(topic_map)


def test_twelve_concepts_reach_minimum_by_splitting() -> None:
    topic_map = make_map(["A", "B", "C"], _chain(12, ["A", "B", "C"]))
    plan = CurriculumEngine().generate_curriculum(topic_map)
    assert_structure(plan)
    assert_prerequisite_order(plan, topic_map)
    assert len(plan.course.seasons) == 7
    assert len(plan.course.lessons) == 28
    assert any(note.startswith("split ") for note in plan.notes)
    assert all(2 <= len(ids) <= 3 for ids in plan.concept_to_lessons.values())
    for ids in plan.concept_to_lessons.values():  # later parts depend on the previous part
        for prev, cur in zip(ids, ids[1:]):
            assert prev in plan.course.lesson(cur).prerequisites


# --------------------------------------------------------------- outcomes


def test_outcome_ids_are_stable_and_referenced(docker_map: TopicMap, docker_plan: CurriculumPlan) -> None:
    course = docker_plan.course
    ids = {o.id for o in course.learning_outcomes}
    assert "lo-docker-architecture" in ids
    assert {"co-foundations", "co-containers-commands", "co-security-production"} <= ids
    for lesson in course.lessons:
        assert lesson.learning_outcome_ids and set(lesson.learning_outcome_ids) <= ids
    for season in course.seasons:
        assert season.project.learning_outcome_ids
        assert set(season.project.learning_outcome_ids) <= ids
    assert set(course.capstone.learning_outcome_ids) == set(docker_plan.outcome_links)
    # Text comes from map data: verb + concept name.
    arch = next(o for o in course.learning_outcomes if o.id == "lo-docker-architecture")
    assert arch.description == "Explain Docker architecture"


def test_coverage_lists_every_course_outcome(docker_plan: CurriculumPlan) -> None:
    rows = docker_plan.coverage()
    course_rows = [r for r in rows if r.level == "course"]
    assert {r.outcome_id for r in course_rows} == set(docker_plan.outcome_links)
    for row in course_rows:
        assert row.lesson_ids
        assert row.capstone
        assert "quiz item" in row.missing  # quiz questions arrive in task 22
        assert "lesson" not in row.missing and "practice task" not in row.missing
    lesson_rows = [r for r in rows if r.level == "lesson"]
    assert all(r.lesson_ids and r.project_seasons for r in lesson_rows)


# ------------------------------------------------- ordering / domain-agnostic


def test_cross_category_prerequisite_never_violates_order() -> None:
    cats = ["Alpha", "Beta", "Gamma"]
    concepts = [
        (f"{cat.lower()}-{i}", f"{cat} topic {i}", cat, "intermediate", [f"{cat.lower()}-{i - 1}"] if i else [])
        for cat in cats
        for i in range(10)
    ]
    # An early-category concept depends on a late-category concept.
    concepts[3] = ("alpha-3", "Alpha topic 3", "Alpha", "intermediate", ["alpha-2", "gamma-4"])
    topic_map = make_map(cats, concepts)
    plan = CurriculumEngine().generate_curriculum(topic_map)
    assert_structure(plan)
    assert_prerequisite_order(plan, topic_map)
    assert any("moved 'alpha-3'" in note for note in plan.notes)


def test_non_tech_domain_gemology() -> None:
    cats = ["Gem basics", "Identification", "Grading", "Trade"]
    concepts = [
        ("what-is-a-gem", "What is a gemstone", "Gem basics", "beginner", []),
        ("crystal-systems", "Crystal systems", "Gem basics", "beginner", ["what-is-a-gem"]),
        ("hardness", "Hardness and the Mohs scale", "Gem basics", "beginner", ["what-is-a-gem"]),
        ("optical-properties", "Optical properties", "Gem basics", "intermediate", ["crystal-systems"]),
        ("using-a-loupe", "Using a loupe", "Identification", "beginner", ["what-is-a-gem"]),
        ("refractometer", "Refractometer readings", "Identification", "intermediate", ["optical-properties"]),
        ("specific-gravity", "Specific gravity", "Identification", "intermediate", ["hardness"]),
        ("inclusions", "Inclusions", "Identification", "intermediate", ["using-a-loupe"]),
        ("synthetics", "Synthetics and simulants", "Identification", "advanced", ["inclusions", "refractometer"]),
        ("four-cs", "The four Cs", "Grading", "beginner", ["what-is-a-gem"]),
        ("color-grading", "Color grading", "Grading", "intermediate", ["four-cs"]),
        ("clarity-grading", "Clarity grading", "Grading", "intermediate", ["four-cs", "inclusions"]),
        ("treatments", "Treatments and enhancements", "Grading", "advanced", ["synthetics"]),
        ("pricing", "Pricing", "Trade", "intermediate", ["color-grading", "clarity-grading"]),
        ("disclosure", "Disclosure and ethics", "Trade", "intermediate", ["treatments"]),
    ]
    topic_map = make_map(cats, concepts, name="Gemology", domain="gemology")
    plan = CurriculumEngine().generate_curriculum(topic_map, CurriculumConstraints(level="beginner"))
    assert_structure(plan)
    assert_prerequisite_order(plan, topic_map)
    assert plan.course.level == "beginner"
    loupe = plan.course.lesson(plan.concept_to_lessons["using-a-loupe"][-1])
    assert loupe.practical


# ----------------------------------------------------------------- property


@st.composite
def random_topic_maps(draw: st.DrawFn) -> TopicMap:
    n_cats = draw(st.integers(1, 6))
    cats = [f"Cat {i}" for i in range(n_cats)]
    n = draw(st.integers(10, 60))
    concepts = []
    for i in range(n):
        pre = draw(st.lists(st.integers(0, i - 1), max_size=3, unique=True)) if i else []
        concepts.append(
            (
                f"k{i:02d}",
                f"Concept {i}",
                cats[draw(st.integers(0, n_cats - 1))],
                draw(st.sampled_from(["beginner", "intermediate", "advanced"])),
                [f"k{p:02d}" for p in pre],
            )
        )
    return make_map(cats, concepts)


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(random_topic_maps())
def test_property_prerequisites_always_precede(topic_map: TopicMap) -> None:
    """Curriculum DAG property: every generated course is valid and no lesson
    precedes its prerequisites.

    **Validates: Requirements 3.1, 3.2, 3.3**
    """
    plan = CurriculumEngine().generate_curriculum(topic_map)
    assert_structure(plan)
    assert_prerequisite_order(plan, topic_map)
