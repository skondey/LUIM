"""Unit tests for the Curriculum Architect sub-agent (task 7.2; Req 3.1, 5.2, 13, 16). Fake LLM, no network."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ddi_ai.agents.curriculum_architect import (
    REVIEW_WARNING,
    ArchitectDraft,
    ArchitectError,
    CurriculumArchitect,
    DemoDraft,
    GapDraft,
    IssueDraft,
    LessonEdit,
    PracticeDraft,
    SeasonEdit,
    SeasonTitlesDraft,
    deterministic_season_titles,
    hours_note,
)
from ddi_ai.agents.gap_research import GapResearcher, make_research_more
from ddi_ai.agents.research_models import Concept, TopicMap
from ddi_ai.agents.researcher import Researcher
from ddi_ai.research.types import PageContent
from ddi_ai.config.loader import load_config
from ddi_ai.curriculum.engine import (
    PHYSICAL_SAFE_MODALITIES,
    CurriculumConstraints,
    CurriculumEngine,
    CurriculumPlan,
)
from ddi_ai.llm import LLMClient
from ddi_ai.models.course import Course

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"
KEYS_ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef", "OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}
CREATED = datetime(2025, 1, 15, 10, 5, tzinfo=UTC)


# ------------------------------------------------------------------ fakes


class FakeLLM:
    """Async stand-in for litellm.acompletion returning queued replies."""

    def __init__(self, *replies: str):
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "choices": [{"message": {"role": "assistant", "content": self.replies.pop(0)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }


async def _no_sleep(_delay: float) -> None:
    return None


def make_architect(*replies: str) -> tuple[CurriculumArchitect, FakeLLM]:
    fake = FakeLLM(*replies)
    llm = LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep)
    return CurriculumArchitect(llm), fake


def draft(**kwargs) -> str:
    return ArchitectDraft(**kwargs).model_dump_json()


def make_map(categories, concepts, *, name="Test Subject", domain="other", **extra) -> TopicMap:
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
        **extra,
    )


def assert_valid(plan: CurriculumPlan) -> None:
    course = plan.course
    assert Course.from_json(course.to_json()) == course
    order = {x.id: i for i, x in enumerate(course.lessons)}
    for lesson in course.lessons:
        for prereq in lesson.prerequisites:
            assert order[prereq] < order[lesson.id], (lesson.id, prereq)
        if lesson.practical:
            assert lesson.practice is not None and lesson.practice.modality not in ("none", "quiz_only")


@pytest.fixture(scope="module")
def docker_map() -> TopicMap:
    return TopicMap.from_json(FIXTURE.read_bytes())


@pytest.fixture(scope="module")
def baseline(docker_map: TopicMap) -> CurriculumPlan:
    return CurriculumEngine().generate_curriculum(docker_map)


def lesson_of(plan: CurriculumPlan, concept_id: str, part: int = 0):
    return plan.course.lesson(plan.concept_to_lessons[concept_id][part])


# --------------------------------------------------------------- baseline


def test_engine_baseline_has_demo_and_practice_per_lesson(baseline: CurriculumPlan) -> None:
    assert_valid(baseline)
    for lesson in baseline.course.lessons:
        assert lesson.practice is not None
        assert lesson.demo.kind in ("slides", "worked_example")  # never claims footage
    run = lesson_of(baseline, "hello-world-container")
    assert run.practical and run.practice.modality == "terminal_sandbox"  # software domain default


async def test_too_small_map_raises_architect_error() -> None:
    small = make_map(["A"], [(f"c{i}", f"Concept {i}", "A", "beginner", []) for i in range(5)])
    architect, fake = make_architect()
    with pytest.raises(ArchitectError, match="deeper research"):
        await architect.design(small)
    assert fake.calls == []


# ------------------------------------------------------------------ edits


async def test_edits_applied(docker_map: TopicMap, baseline: CurriculumPlan) -> None:
    run_id = lesson_of(baseline, "hello-world-container").id
    arch_id = lesson_of(baseline, "docker-architecture").id
    reply = draft(
        seasons=[SeasonEdit(number=1, title="Docker Foundations", short_title="Foundations", summary="What Docker is.")],
        lessons=[
            LessonEdit(
                id=run_id,
                title="Run your first container",
                short_title="Your first container",
                summary="Pull and run the hello-world image.",
                duration_minutes=9,
                demo=DemoDraft(kind="screen_capture", rationale="real commands", steps=["docker run hello-world"]),
                practice=PracticeDraft(
                    modality="terminal_sandbox",
                    task="Run hello-world.",
                    auto_validatable=True,
                    validator_hint="a container from image hello-world exited with code 0",
                ),
            ),
            LessonEdit(
                id=arch_id,
                demo=DemoDraft(kind="slides", rationale="diagram of client, daemon, registry"),
                practice=PracticeDraft(modality="quiz_only"),
            ),
        ],
    )
    architect, fake = make_architect(reply)
    result = await architect.design(docker_map)

    assert result.draft_applied
    assert_valid(result.plan)
    course = result.plan.course
    run = course.lesson(run_id)
    assert (run.title, run.short_title, run.duration_minutes) == ("Run your first container", "Your first container", 9)
    assert run.summary == "Pull and run the hello-world image."
    assert run.demo.kind == "screen_capture" and run.demo.requires_sandbox_execution
    assert run.practice.auto_validatable and "hello-world" in run.practice.validator_hint
    assert course.lesson(arch_id).demo.kind == "slides"
    season = course.seasons[0]
    assert (season.title, season.short_title) == ("Docker Foundations", "Foundations")
    assert any(c.startswith(f"{run_id}: updated") for c in result.changes)
    # Structure is engine-owned: ids and prerequisites unchanged.
    assert [(x.id, x.prerequisites) for x in course.lessons] == [
        (x.id, x.prerequisites) for x in baseline.course.lessons
    ]
    # Routed to the architect model, prompt carries baseline ids and concepts.
    assert "claude-sonnet-5-5" in fake.calls[0]["model"]
    prompt = fake.calls[0]["messages"][-1]["content"]
    assert run_id in prompt and "hello-world-container" in prompt and "Docker" in prompt
    assert result.tokens == 150 and result.cost_usd > 0


async def test_unknown_lesson_id_ignored(docker_map: TopicMap, baseline: CurriculumPlan) -> None:
    architect, _ = make_architect(draft(lessons=[LessonEdit(id="s99e01", title="Ghost lesson")]))
    result = await architect.design(docker_map)
    assert any("s99e01" in w for w in result.warnings)
    assert result.plan.course.lessons == baseline.course.lessons


async def test_screen_capture_on_non_software_theory_lesson_downgraded(docker_map: TopicMap) -> None:
    law_like = docker_map.model_copy(update={"domain": "law"})
    plan = CurriculumEngine().generate_curriculum(law_like)
    theory = lesson_of(plan, "docker-architecture")
    assert not theory.practical
    architect, _ = make_architect(
        draft(lessons=[LessonEdit(id=theory.id, demo=DemoDraft(kind="screen_capture", steps=["show it"]))])
    )
    result = await architect.design(law_like)
    lesson = result.plan.course.lesson(theory.id)
    assert lesson.demo.kind == "worked_example" and not lesson.demo.requires_sandbox_execution
    assert any("downgraded" in w for w in result.warnings)


async def test_generated_video_kept_as_suggestion(docker_map: TopicMap, baseline: CurriculumPlan) -> None:
    lid = lesson_of(baseline, "image-layers").id
    architect, _ = make_architect(
        draft(lessons=[LessonEdit(id=lid, demo=DemoDraft(kind="generated_video", rationale="layer stacking"))])
    )
    result = await architect.design(docker_map)
    demo = result.plan.course.lesson(lid).demo
    assert demo.kind == "animation" and "generated_video suggested" in demo.rationale


async def test_practical_lesson_without_hands_on_reverted(docker_map: TopicMap, baseline: CurriculumPlan) -> None:
    run = lesson_of(baseline, "hello-world-container")
    architect, _ = make_architect(
        draft(lessons=[LessonEdit(id=run.id, title="Just a quiz", practice=PracticeDraft(modality="quiz_only"))])
    )
    result = await architect.design(docker_map)
    assert result.plan.course.lesson(run.id) == run
    assert any(w.startswith(f"{run.id}: edit reverted") for w in result.warnings)
    assert_valid(result.plan)


async def test_review_required_adds_warning(docker_map: TopicMap) -> None:
    flagged = docker_map.model_copy(update={"review_required": True, "review_reason": "Legal subject"})
    architect, _ = make_architect(draft())
    result = await architect.design(flagged)
    assert any(w.startswith(REVIEW_WARNING) and "Legal subject" in w for w in result.warnings)


# ---------------------------------------------------------- physical skill

KNIFE_CONCEPTS = [
    ("knife-anatomy", "Knife anatomy", "Knife basics", "beginner", []),
    ("choosing-a-knife", "Choosing a knife", "Knife basics", "beginner", ["knife-anatomy"]),
    ("honing", "Using a honing steel", "Knife basics", "intermediate", ["choosing-a-knife"]),
    ("grip", "Holding the knife", "Knife basics", "beginner", ["choosing-a-knife"]),
    ("claw", "Using the claw grip", "Cuts", "beginner", ["grip"]),
    ("rock-chop", "The rock chop", "Cuts", "beginner", ["claw"]),
    ("julienne", "Julienne", "Cuts", "intermediate", ["rock-chop"]),
    ("brunoise", "Brunoise", "Cuts", "intermediate", ["julienne"]),
    ("dice-onion", "Dicing an onion", "Kitchen practice", "intermediate", ["rock-chop"]),
    ("chiffonade", "Chiffonade", "Kitchen practice", "intermediate", ["rock-chop"]),
    ("knife-safety", "Knife safety", "Kitchen practice", "beginner", ["grip"]),
    ("knife-care", "Knife care", "Kitchen practice", "beginner", ["honing"]),
]


async def test_physical_skill_forces_non_physical_practice_and_note() -> None:
    if "physical_skill" not in TopicMap.model_fields:
        pytest.skip("TopicMap has no physical_skill field yet")
    extra: dict = {"physical_skill": True}
    if "safety_notes" in TopicMap.model_fields:
        extra["safety_notes"] = ["Keep the guiding hand's fingertips curled away from the blade."]
    knife = make_map(
        ["Knife basics", "Cuts", "Kitchen practice"], KNIFE_CONCEPTS, name="Knife Skills", domain="trades", **extra
    )
    plan = CurriculumEngine().generate_curriculum(knife)
    practical = next(x for x in plan.course.lessons if x.practical)
    architect, _ = make_architect(
        draft(
            lessons=[
                LessonEdit(
                    id=practical.id,
                    demo=DemoDraft(kind="screen_capture", steps=["film the cut"]),
                    practice=PracticeDraft(modality="terminal_sandbox", task="Dice an onion."),
                )
            ]
        )
    )
    result = await architect.design(knife)
    assert_valid(result.plan)
    lesson = result.plan.course.lesson(practical.id)
    assert lesson.practice.modality == "simulation"
    assert lesson.practice.physical_practice_note
    assert lesson.demo.kind != "screen_capture"  # no fabricated footage
    for x in result.plan.course.lessons:
        assert x.practice.modality in PHYSICAL_SAFE_MODALITIES
        if x.practical:
            assert x.practice.physical_practice_note


# ------------------------------------------------------------------- gaps


async def test_gaps_recorded_in_notes_without_research_more(docker_map: TopicMap) -> None:
    architect, _ = make_architect(draft(gaps=[GapDraft(name="Docker contexts", why="remote engines", season=1)]))
    result = await architect.design(docker_map)
    assert "coverage gap: Docker contexts (remote engines)" in result.plan.notes
    assert [g.name for g in result.gaps] == ["Docker contexts"]


async def test_research_more_called_once_and_rerun(docker_map: TopicMap) -> None:
    gap = GapDraft(name="Docker contexts", why="remote engines")
    architect, fake = make_architect(draft(gaps=[gap]), draft(gaps=[GapDraft(name="BuildKit", why="faster builds")]))
    extra = Concept(
        id="docker-contexts",
        name="Docker contexts",
        category="Foundations",
        difficulty="intermediate",
        prerequisites=["docker-cli-basics"],
        source_ids=["S1"],
    )
    data = docker_map.model_dump()
    richer = TopicMap.model_validate({**data, "concepts": [*data["concepts"], extra.model_dump()]})
    calls: list[list[str]] = []

    async def research_more(names: list[str]) -> TopicMap:
        calls.append(names)
        return richer

    result = await architect.design(docker_map, research_more=research_more)
    assert calls == [["Docker contexts"]]
    assert len(fake.calls) == 2
    assert "docker-contexts" in result.plan.concept_to_lessons
    assert "coverage gap: BuildKit (faster builds)" in result.plan.notes  # max one research iteration
    assert any(c.startswith("re-planned") for c in result.changes)
    assert_valid(result.plan)


# ------------------------------------------------------------------ drops


async def test_drop_issue_applied_and_edits_rekeyed(docker_map: TopicMap, baseline: CurriculumPlan) -> None:
    cli = lesson_of(baseline, "docker-cli-basics")
    run = lesson_of(baseline, "hello-world-container")
    architect, _ = make_architect(
        draft(
            lessons=[LessonEdit(id=run.id, title="Run your first container")],
            issues=[IssueDraft(lesson_id=cli.id, action="drop", reason="CLI reference, not a skill")],
        ),
        "{}",  # season retitle reply, used only if the drop re-partitions the seasons
    )
    result = await architect.design(docker_map)
    plan = result.plan
    assert len(plan.course.lessons) == len(baseline.course.lessons) - 1
    assert "docker-cli-basics" not in plan.concept_to_lessons
    assert any(x.id == "docker-cli-basics" and x.reason == "excluded" for x in plan.excluded)
    assert any("docker-cli-basics" in c and "dropped" in c for c in result.changes)
    assert lesson_of(plan, "hello-world-container").title == "Run your first container"
    assert_valid(plan)


async def test_drop_not_applied_when_course_would_need_padding() -> None:
    cats = [f"Part {i}" for i in range(7)]
    concepts = [
        (f"c{i:02d}", f"Concept {i}", cats[i // 4], "beginner", [f"c{i - 1:02d}"] if i else [])
        for i in range(28)
    ]
    topic_map = make_map(cats, concepts)
    plan = CurriculumEngine().generate_curriculum(topic_map)
    target = lesson_of(plan, "c10").id
    architect, _ = make_architect(draft(issues=[IssueDraft(lesson_id=target, reason="filler")]))
    result = await architect.design(topic_map)
    assert len(result.plan.course.lessons) == 28
    assert "c10" in result.plan.concept_to_lessons
    assert any(w.startswith(f"not dropping {target}") for w in result.warnings)
    assert not any("dropped" in c for c in result.changes)


# --------------------------------------------------------------- failure


async def test_llm_failure_returns_baseline(docker_map: TopicMap, baseline: CurriculumPlan) -> None:
    architect, fake = make_architect("not json at all", "still not json")
    result = await architect.design(docker_map, CurriculumConstraints())
    assert not result.draft_applied
    # Engine structure untouched; only the season titles get the deterministic tidy-up.
    assert result.plan.course.lessons == baseline.course.lessons
    expected = deterministic_season_titles(docker_map, baseline)
    assert [(s.title, s.short_title) for s in result.plan.course.seasons] == [
        expected[n] for n in sorted(expected)
    ]
    assert any("baseline" in w for w in result.warnings)
    assert len(fake.calls) == 2  # first try + one repair


async def test_duration_edits_ignored_with_hours_target(docker_map: TopicMap) -> None:
    constraints = CurriculumConstraints(target_total_hours=8)
    plan = CurriculumEngine().generate_curriculum(docker_map, constraints)
    lid = plan.course.lessons[3].id
    architect, _ = make_architect(draft(lessons=[LessonEdit(id=lid, duration_minutes=15)]))
    result = await architect.design(docker_map, constraints)
    assert result.plan.course.total_minutes == plan.course.total_minutes
    assert any("duration edits ignored" in w for w in result.warnings)


# ---------------------------------------------------------- season titles

ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI"]


def repartitioning_drop(topic_map: TopicMap, plan: CurriculumPlan) -> tuple[str, str]:
    """(lesson id, concept id) of a drop the architect accepts and that changes the season titles."""
    engine = CurriculumEngine()
    titles = [s.title for s in plan.course.seasons]
    for cid, ids in plan.concept_to_lessons.items():
        if len(ids) != 1:
            continue
        try:
            candidate = engine.generate_curriculum(topic_map, CurriculumConstraints(exclude_concept_ids=[cid]))
        except Exception:  # noqa: BLE001 - this concept cannot be dropped; try the next one
            continue
        if len(candidate.course.lessons) == len(plan.course.lessons) - 1 and [
            s.title for s in candidate.course.seasons
        ] != titles:
            return ids[0], cid
    pytest.skip("no single drop re-partitions the docker fixture")


def spec_titles(topic_map: TopicMap, plan: CurriculumPlan) -> dict[int, str]:
    """Expected deterministic titles, straight from the rule (the docker fixture moves no concept)."""
    concept_of = {lid: cid for cid, ids in plan.concept_to_lessons.items() for lid in ids}
    cats = {
        s.number: list(dict.fromkeys(topic_map.concept(concept_of[x.id]).category for x in s.lessons))
        for s in plan.course.seasons
    }
    spread: dict[str, list[int]] = {}
    for number, names in cats.items():
        for name in names:
            spread.setdefault(name, []).append(number)
    out = {}
    for number, names in cats.items():
        labels = [f"{c} {ROMAN[spread[c].index(number)]}" if len(spread[c]) > 1 else c for c in names]
        if len(labels) == 1:
            out[number] = labels[0]
        elif len(labels) == 2:
            out[number] = f"{labels[0]} and {labels[1]}"
        else:
            out[number] = f"{labels[0]} and more"
    return out


def assert_clean_titles(plan: CurriculumPlan) -> None:
    seasons = plan.course.seasons
    titles = [s.title.lower() for s in seasons]
    shorts = [s.short_title.lower() for s in seasons]
    assert len(set(titles)) == len(titles) and len(set(shorts)) == len(shorts)
    for s in seasons:
        assert "(Part" not in s.title
        assert len(s.short_title.split()) <= 6


async def test_seasons_retitled_after_repartitioning_drop(docker_map: TopicMap, baseline: CurriculumPlan) -> None:
    lesson_id, concept_id = repartitioning_drop(docker_map, baseline)
    n_seasons = len(baseline.course.seasons) + 1  # generous: replies for unknown numbers are ignored
    titles = SeasonTitlesDraft(
        seasons=[
            SeasonEdit(number=n, title=f"Docker step {n} skills", short_title=f"Step {n}", summary="What it covers.")
            for n in range(1, n_seasons + 1)
        ]
    ).model_dump_json()
    architect, fake = make_architect(
        draft(issues=[IssueDraft(lesson_id=lesson_id, reason="not a skill")], seasons=[SeasonEdit(number=1, title="Old")]),
        titles,
    )
    result = await architect.design(docker_map)

    assert concept_id not in result.plan.concept_to_lessons
    seasons = result.plan.course.seasons
    assert [s.title for s in seasons] == [f"Docker step {s.number} skills" for s in seasons]
    assert (seasons[0].short_title, seasons[0].summary) == ("Step 1", "What it covers.")
    assert seasons[0].project.title == "Season 1 project: Docker step 1 skills"
    assert not any("edit dropped" in w for w in result.warnings)
    assert any("retitled" in c for c in result.changes)
    assert len(fake.calls) == 2 and "haiku" in fake.calls[1]["model"]  # one small cheap call
    assert seasons[0].lessons[0].title in fake.calls[1]["messages"][-1]["content"]
    assert_clean_titles(result.plan)
    assert_valid(result.plan)


async def test_retitle_failure_falls_back_to_category_titles(docker_map: TopicMap, baseline: CurriculumPlan) -> None:
    lesson_id, _ = repartitioning_drop(docker_map, baseline)
    architect, fake = make_architect(
        draft(issues=[IssueDraft(lesson_id=lesson_id, reason="not a skill")]), "not json", "still not json"
    )
    result = await architect.design(docker_map)
    assert any("season retitle failed" in w for w in result.warnings)
    assert len(fake.calls) == 3
    expected = spec_titles(docker_map, result.plan)
    assert {s.number: s.title for s in result.plan.course.seasons} == expected
    for title in expected.values():  # at most two categories joined, roman numerals for split ones
        assert title.count(" and ") <= 1
    assert_clean_titles(result.plan)
    assert_valid(result.plan)


def test_deterministic_titles_on_baseline(docker_map: TopicMap, baseline: CurriculumPlan) -> None:
    titles = deterministic_season_titles(docker_map, baseline)
    assert {n: t for n, (t, _) in titles.items()} == spec_titles(docker_map, baseline)
    assert all("(Part" not in t and len(s.split()) <= 6 for t, s in titles.values())


def test_hours_note_reports_achievable_maximum(docker_map: TopicMap, baseline: CurriculumPlan) -> None:
    c = CurriculumConstraints(target_total_hours=40)
    plan = CurriculumEngine().generate_curriculum(docker_map, c)
    note = hours_note(plan, c)
    n = len(plan.course.lessons)
    assert note is not None and f"{n * c.max_lesson_minutes / 60:.2f} h at most" in note
    assert hours_note(baseline, CurriculumConstraints()) is None


# ------------------------------------------------- gap research wiring


class KeywordWeb:
    """Fake web tool: pages for queries containing a keyword."""

    def __init__(self, pages: dict[str, list[PageContent]]):
        self.pages = pages
        self.queries: list[str] = []

    async def search(self, query, max_results=10):
        return []

    async def fetch(self, url):
        raise AssertionError("not used")

    async def search_and_fetch(self, query, max_results=5):
        self.queries.append(query)
        return [p for key, pages in self.pages.items() if key in query.lower() for p in pages][:max_results]


async def test_gap_research_adapter_adds_concepts_and_reruns(docker_map: TopicMap, baseline: CurriculumPlan) -> None:
    url = "https://docs.docker.com/engine/manage-resources/contexts/"
    page = PageContent(
        url=url, final_url=url, title="Docker contexts",
        text="A Docker context holds the endpoint and TLS settings used to talk to a Docker Engine.",
        fetched_at=CREATED,
    )
    gap_reply = json.dumps(
        {
            "categories": [],
            "concepts": [
                {
                    "id": "docker-contexts",
                    "name": "Docker contexts",
                    "summary": "Switching the CLI between Docker Engines.",
                    "category": "Foundations",
                    "difficulty": "intermediate",
                    "prerequisites": ["docker-cli-basics"],
                    "source_ids": ["S5"],
                    "gap": "Docker contexts",
                }
            ],
            "scope_notes": [],
        }
    )
    architect, fake = make_architect(
        draft(gaps=[GapDraft(name="Docker contexts", why="remote engines")]), gap_reply, draft()
    )
    web = KeywordWeb({"contexts": [page]})
    results: list = []
    research_more = make_research_more(GapResearcher(Researcher(architect.llm, web)), docker_map, results=results)

    result = await architect.design(docker_map, research_more=research_more)

    assert results[0].added_concepts == ["docker-contexts"] and results[0].failed == []
    assert web.queries[:2] == ["Docker Docker contexts", "Docker Docker contexts guide"]
    assert len(fake.calls) == 3  # draft, gap research, re-planned draft
    assert "docker-contexts" in result.plan.concept_to_lessons
    assert len(result.plan.course.lessons) > len(baseline.course.lessons)
    assert not any(n.startswith("coverage gap") for n in result.plan.notes)
    assert result.gaps == []
    assert any(c.startswith("re-planned") for c in result.changes)
    assert result.cost_usd >= results[0].cost_usd > 0
    assert_valid(result.plan)
