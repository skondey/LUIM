"""Unit tests for the Scriptwriter sub-agent (task 9.2; Req 5.3). Fake LLM, no network."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.agents.research_models import Concept, SourceRef, TopicMap
from ddi_ai.agents.scriptwriter import (
    ConceptPointDraft,
    LessonScriptDocument,
    LexicalResearchRetriever,
    NarrationDraft,
    SampleDraft,
    ScriptDraft,
    Scriptwriter,
    ScriptwriterError,
    build_timeline,
    estimate_seconds,
    lesson_concept_ids,
    load_course,
    script_keys,
)
from ddi_ai.config.loader import load_config
from ddi_ai.curriculum.engine import CurriculumEngine, CurriculumPlan
from ddi_ai.llm import LLMClient
from ddi_ai.models.course import Course
from ddi_ai.research.types import Citation
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.templates.lesson_scripts import ILLUSTRATION_NOTE, parse_section_markers

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"
KEYS_ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef", "OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}
CREATED = datetime(2025, 1, 15, 10, 5, tzinfo=UTC)
SECTIONS = ("title_card", "concept", "demo", "exercise", "summary")


# ------------------------------------------------------------------ fakes


class FakeLLM:
    """Async stand-in for litellm.acompletion; ``reply`` is a string or ``kwargs -> str``."""

    def __init__(self, reply):
        self.reply = reply
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        text = self.reply(kwargs) if callable(self.reply) else self.reply
        return {
            "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }


async def _no_sleep(_delay: float) -> None:
    return None


def make_writer(reply, **kwargs) -> tuple[Scriptwriter, FakeLLM]:
    fake = FakeLLM(reply)
    llm = LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep)
    # Tests here pin one LLM call per lesson; narrate-over-demo is covered in test_scriptwriter_demo.py.
    kwargs.setdefault("demo_ratio_target", 0.0)
    return Scriptwriter(llm, **kwargs), fake


def draft_json(*, citations=("S1",), with_code=True, narration_extra: str = "") -> str:
    code = SampleDraft(code="docker run hello-world", language="bash") if with_code else None
    return ScriptDraft(
        hook="Run your first container and see what happens.",
        concepts=[
            ConceptPointDraft(
                heading="Images and containers",
                explanation="An image is a template; a container is a running instance of it.",
                example="Like a recipe and the meal cooked from it.",
                code=code,
                citations=list(citations),
            ),
            ConceptPointDraft(heading="", explanation="dropped: no heading"),
        ],
        demo_steps=["pull the hello-world image", "run it and read the output"],
        demo_samples=[
            SampleDraft(code="$ docker pull hello-world\n$ docker run hello-world", language="Bash", caption="Terminal")
        ] if with_code else [],
        exercise_samples=[SampleDraft(code="docker ps -a", language="bash")] if with_code else [],
        takeaways=["docker run starts a container from an image"],
        narration=[
            NarrationDraft(
                section=s,
                narration=f"Narration for {s}. " + "word " * 40 + narration_extra,
                citations=list(citations),
            )
            for s in SECTIONS
        ]
        + [NarrationDraft(section="credits", narration="unknown section")],
    ).model_dump_json()


@pytest.fixture(scope="module")
def docker_map() -> TopicMap:
    return TopicMap.from_json(FIXTURE.read_bytes())


@pytest.fixture(scope="module")
def docker_plan(docker_map: TopicMap) -> CurriculumPlan:
    return CurriculumEngine().generate_curriculum(docker_map)


def hello_lesson_id(plan: CurriculumPlan) -> str:
    return plan.concept_to_lessons["hello-world-container"][0]


def source(n: int, title: str) -> SourceRef:
    return SourceRef(
        id=f"S{n}",
        citation=Citation(title=title, url=f"https://example.org/{n}", accessed_at=CREATED, publisher="example.org"),
    )


LAW_CONCEPTS = [
    ("offer", "Offer", "Formation", "beginner", []),
    ("acceptance", "Acceptance", "Formation", "beginner", ["offer"]),
    ("consideration", "Consideration", "Formation", "beginner", ["acceptance"]),
    ("intention", "Intention to create legal relations", "Formation", "intermediate", ["consideration"]),
    ("capacity", "Capacity", "Validity", "beginner", ["offer"]),
    ("misrepresentation", "Misrepresentation", "Validity", "intermediate", ["capacity"]),
    ("mistake", "Mistake", "Validity", "intermediate", ["misrepresentation"]),
    ("duress", "Duress", "Validity", "intermediate", ["capacity"]),
    ("breach", "Breach of contract", "Remedies", "beginner", ["intention"]),
    ("damages", "Damages", "Remedies", "intermediate", ["breach"]),
    ("specific-performance", "Specific performance", "Remedies", "advanced", ["damages"]),
    ("termination", "Termination", "Remedies", "intermediate", ["breach"]),
]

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


def make_map(categories, concepts, *, name, domain, **extra) -> TopicMap:
    return TopicMap(
        program_name=name,
        resolved_name=name,
        domain=domain,
        categories=categories,
        concepts=[
            Concept(
                id=cid, name=cname, category=cat, difficulty=diff, prerequisites=pre,
                summary=f"What {cname.lower()} means and how it is applied.", source_ids=["S1"],
            )
            for cid, cname, cat, diff, pre in concepts
        ],
        sources=[source(1, f"{name} primer")],
        created_at=CREATED,
        **extra,
    )


# -------------------------------------------------------------- retrieval


async def test_retriever_ranks_matching_concept_first(docker_map: TopicMap) -> None:
    retriever = LexicalResearchRetriever.from_topic_map(docker_map)
    ranked = retriever.rank("image layers content digests")
    assert ranked[0].id == "concept:image-layers"
    assert ranked[0].source_ids == ("S2",)
    assert all(a.score >= b.score for a, b in zip(ranked, ranked[1:]))
    assert len(await retriever.retrieve("image layers", k=2)) == 2


async def test_retriever_boosts_lesson_concepts_without_lexical_match(docker_map: TopicMap) -> None:
    retriever = LexicalResearchRetriever.from_topic_map(docker_map)
    hits = await retriever.retrieve("zzzqqq", concept_ids=["exec-and-logs"])
    assert [h.id for h in hits] == ["concept:exec-and-logs"]
    assert await retriever.retrieve("zzzqqq") == []
    # boost beats a stronger lexical match on another concept
    boosted = retriever.rank("image layers", concept_ids=["exec-and-logs"])
    assert boosted[0].id == "concept:exec-and-logs"


def test_retriever_from_storage_uses_latest_map_and_notes(tmp_path, docker_map: TopicMap) -> None:
    storage = LocalFileStorage(tmp_path)
    old = docker_map.model_copy(update={"summary": "old summary"})
    storage.save("research/docker/20240101T000000000000Z/topic_map.json", old.to_json().encode())
    storage.save("research/docker/20250101T000000000000Z/topic_map.json", docker_map.to_json().encode())
    storage.save(
        "research/docker/20250101T000000000000Z/sources.json",
        json.dumps([{"id": "S1", "final_url": "https://docs.docker.com/get-started/overview/"}]).encode(),
    )
    storage.save(
        "research/docker/20250101T000000000000Z/notes.json",
        json.dumps({"failed": ["BuildKit internals"], "warnings": ["safety gap not covered by sources: x"]}).encode(),
    )
    retriever, topic_map, key = LexicalResearchRetriever.from_storage(storage, "Docker")
    assert key.startswith("research/docker/2025") and topic_map.summary == docker_map.summary
    top = retriever.rank("BuildKit internals")[0]
    assert top.kind == "note" and "not covered by sources" in top.text
    assert any("overview" in s.text for s in retriever.snippets if s.kind == "source")
    with pytest.raises(ScriptwriterError, match="no topic_map.json"):
        LexicalResearchRetriever.from_storage(storage, "beekeeping")


def test_lesson_concept_ids_from_outcomes(docker_map: TopicMap, docker_plan: CurriculumPlan) -> None:
    for cid, lesson_ids in docker_plan.concept_to_lessons.items():
        for lesson_id in lesson_ids:
            assert lesson_concept_ids(docker_plan.course.lesson(lesson_id), docker_map) == [cid]


# --------------------------------------------------------------- timeline


@settings(max_examples=200, deadline=None)
@given(
    texts=st.lists(st.text(alphabet=st.sampled_from("ab \n"), max_size=300), min_size=1, max_size=8),
    wpm=st.floats(min_value=60, max_value=300),
    min_seconds=st.floats(min_value=0.5, max_value=30),
)
def test_timeline_is_contiguous_and_strictly_increasing(texts, wpm, min_seconds) -> None:
    """Property: shot boundaries start at 0, never overlap or go backwards, and add up.

    **Validates: Requirements 5.3**
    """
    timeline = build_timeline(texts, wpm, min_seconds)
    assert len(timeline) == len(texts)
    assert timeline[0][0] == 0.0
    for start, end in timeline:
        assert end > start
    for (_, end), (start, _) in zip(timeline, timeline[1:]):
        assert end == start
    total = 0.0
    for text in texts:
        total += max(min_seconds, estimate_seconds(text, wpm))
    assert abs(timeline[-1][1] - total) <= 0.051


def test_timeline_uses_words_per_minute() -> None:
    assert build_timeline(["word " * 150, ""], 150, 3.0) == [(0.0, 60.0), (60.0, 63.0)]
    assert estimate_seconds("one two three", 180) == pytest.approx(1.0)
    with pytest.raises(ValueError):
        build_timeline(["x"], 150, 0.1)


# ------------------------------------------------------- technical lesson


async def test_docker_script_markdown_and_json(tmp_path, docker_map, docker_plan) -> None:
    lesson_id = hello_lesson_id(docker_plan)
    writer, fake = make_writer(draft_json(citations=("S1", "S99")))
    script = await writer.write(docker_plan.course, lesson_id, docker_map)
    doc, md = script.document, script.markdown

    # template structure + code samples
    assert doc.template == "hands_on.md" and doc.technical and not doc.physical_skill
    assert "```bash" in md and "docker run hello-world" in md
    assert [s.section for s in doc.sections] == ["title_card", "concept", "demo", "exercise", "summary"]
    demo = next(s for s in doc.sections if s.section == "demo")
    assert demo.samples[0].kind == "terminal"
    assert demo.samples[0].commands == ["docker pull hello-world", "docker run hello-world"]
    assert next(s for s in doc.sections if s.section == "concept").samples[0].code == "docker run hello-world"

    # timestamps: contiguous from 0, written into the markers too
    assert doc.sections[0].start_seconds == 0.0
    for a, b in zip(doc.sections, doc.sections[1:]):
        assert a.end_seconds == b.start_seconds and a.end_seconds > a.start_seconds
    assert doc.estimated_seconds == doc.sections[-1].end_seconds
    markers = parse_section_markers(md)
    assert [m.section for m in markers] == [s.section for s in doc.sections]
    for marker, section in zip(markers, doc.sections):
        assert float(marker.attrs["start"]) == section.start_seconds
        assert float(marker.attrs["end"]) == section.end_seconds
        assert marker.shot == section.shot
        assert section.narration.startswith(f"Narration for {section.section}.")
        assert section.word_count == len(section.narration.split())
    assert "**Narration** [0:00 - " in md

    # citations: unknown ids dropped, sources listed
    assert all(s.citations == ["S1"] for s in doc.sections)
    assert [c.id for c in doc.citations] == ["S1"]
    assert "## Sources" in md and "https://docs.docker.com/get-started/" in md
    assert any("S99" in w for w in doc.warnings)
    assert any("credits" in w for w in doc.warnings)
    assert script.cost_usd > 0 and script.tokens == 150

    # prompt carries the research and the code rule
    prompt = fake.calls[0]["messages"][-1]["content"]
    assert "Pulling and running the hello-world image" in prompt
    assert "ALLOWED" in prompt and "NOT ALLOWED" not in prompt

    # saved as courses/<slug>/scripts/<lesson>.md|.json
    storage = LocalFileStorage(tmp_path)
    keys = script.save(storage)
    assert keys == list(script_keys("docker", lesson_id)) == [
        f"courses/docker/scripts/{lesson_id}.md",
        f"courses/docker/scripts/{lesson_id}.json",
    ]
    assert storage.read_bytes(keys[0]).decode("utf-8") == md
    assert LessonScriptDocument.from_json(storage.read_bytes(keys[1])) == doc


async def test_unknown_lesson_raises(docker_map, docker_plan) -> None:
    writer, fake = make_writer(draft_json())
    with pytest.raises(ScriptwriterError, match="no lesson"):
        await writer.write(docker_plan.course, "s99e99", docker_map)
    assert fake.calls == []


async def test_unusable_draft_falls_back_to_research(docker_map, docker_plan) -> None:
    lesson_id = hello_lesson_id(docker_plan)
    writer, fake = make_writer("not json at all")
    script = await writer.write(docker_plan.course, lesson_id, docker_map)
    doc = script.document
    assert len(fake.calls) == 2  # one repair attempt
    assert doc.draft_applied is False
    assert any("draft unusable" in w for w in doc.warnings)
    assert "### Running your first container" in script.markdown  # concept name from research
    assert all(s.narration.strip() for s in doc.sections)
    assert "```" not in script.markdown


async def test_words_per_minute_changes_timestamps(docker_map, docker_plan) -> None:
    lesson_id = hello_lesson_id(docker_plan)
    slow, _ = make_writer(draft_json(), words_per_minute=100)
    fast, _ = make_writer(draft_json(), words_per_minute=200)
    a = (await slow.write(docker_plan.course, lesson_id, docker_map)).document
    b = (await fast.write(docker_plan.course, lesson_id, docker_map)).document
    assert a.estimated_seconds > b.estimated_seconds
    assert a.words_per_minute == 100 and b.words_per_minute == 200


# --------------------------------------------------- non-technical subjects


async def test_law_lesson_has_no_code_blocks() -> None:
    law = make_map(["Formation", "Validity", "Remedies"], LAW_CONCEPTS, name="Contract Law", domain="law")
    course = CurriculumEngine().generate_curriculum(law).course
    reply = draft_json(narration_extra=" ```python\nprint('x')\n``` ")  # a misbehaving model
    for lesson in course.lessons[:3]:
        writer, fake = make_writer(reply)
        script = await writer.write(course, lesson.id, law)
        doc = script.document
        assert not doc.technical
        assert "```" not in script.markdown and "~~~" not in script.markdown
        assert all(not s.samples for s in doc.sections)
        assert all("print(" not in s.narration for s in doc.sections)
        assert any("not a technical subject" in w for w in doc.warnings)
        assert "NOT ALLOWED" in fake.calls[0]["messages"][-1]["content"]
        assert [c.id for c in doc.citations] == ["S1"]


async def test_physical_skill_never_gets_screen_capture() -> None:
    knife = make_map(
        ["Knife basics", "Cuts", "Kitchen practice"], KNIFE_CONCEPTS, name="Knife Skills", domain="trades",
        physical_skill=True, safety_notes=["Keep the guiding hand's fingertips curled away from the blade."],
    )
    course = CurriculumEngine().generate_curriculum(knife).course
    data = course.model_dump()
    data["seasons"][0]["lessons"][0]["demo"] = {
        "kind": "screen_capture", "rationale": "", "steps": ["film the cut"], "requires_sandbox_execution": True,
    }
    course = Course.model_validate(data)
    lesson_id = course.seasons[0].lessons[0].id

    writer, fake = make_writer(draft_json())
    script = await writer.write(course, lesson_id, knife)
    doc = script.document
    assert doc.physical_skill and not doc.technical
    assert all(s.shot != "screen_capture" for s in doc.sections)
    assert any("physical skill" in w for w in doc.warnings)
    assert ILLUSTRATION_NOTE in script.markdown
    assert "```" not in script.markdown
    assert "Keep the guiding hand" in fake.calls[0]["messages"][-1]["content"]  # safety notes reach the model


# -------------------------------------------------------------------- CLI


def test_load_course_prefers_saved_spec(tmp_path, docker_map, docker_plan) -> None:
    storage = LocalFileStorage(tmp_path)
    course, source = load_course(storage, "docker", docker_map)
    assert "baseline" in source and course.slug == "docker"
    saved = docker_plan.course.model_copy(update={"title": "Saved Docker course"})
    storage.save("courses/docker/spec/course.json", saved.to_json().encode())
    course, source = load_course(storage, "docker", docker_map)
    assert source == "courses/docker/spec/course.json" and course.title == "Saved Docker course"
