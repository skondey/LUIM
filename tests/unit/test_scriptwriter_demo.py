"""Narrate-over-demo scripts (C3/C4: demo-heavy technical lessons). Fake LLM, no network."""

from __future__ import annotations

import json

import pytest

from ddi_ai.agents.research_models import TopicMap
from ddi_ai.agents.scriptwriter import (
    ConceptPointDraft,
    DemoSegmentDraft,
    NarrationDraft,
    SampleDraft,
    ScriptDraft,
    ScriptSample,
    Scriptwriter,
    demo_issues,
    demo_policy,
    demo_ratio_for,
    save_script_files,
)
from ddi_ai.config.loader import load_config
from ddi_ai.curriculum.engine import CurriculumEngine
from ddi_ai.llm import LLMClient
from ddi_ai.orchestrator.phases import _demo_policy_stale
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.templates.lesson_scripts import parse_section_markers
from tests.unit.test_scriptwriter import (
    FIXTURE,
    KEYS_ENV,
    KNIFE_CONCEPTS,
    LAW_CONCEPTS,
    FakeLLM,
    _no_sleep,
    hello_lesson_id,
    make_map,
)

TARGET = 0.6
SHORT = ("title_card", "concept", "exercise", "summary")


@pytest.fixture(scope="module")
def docker_map() -> TopicMap:
    return TopicMap.from_json(FIXTURE.read_bytes())


@pytest.fixture(scope="module")
def docker_plan(docker_map):
    return CurriculumEngine().generate_curriculum(docker_map)


def writer_for(reply, target=TARGET):
    fake = FakeLLM(reply)
    llm = LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep)
    return Scriptwriter(llm, demo_ratio_target=target), fake


def heavy_draft() -> str:
    """Two narrate-over-demo segments carry most of the words; a third one is unusable."""
    return ScriptDraft(
        hook="Run containers and watch what happens.",
        concepts=[
            ConceptPointDraft(
                heading="Images and containers",
                explanation="An image is a template; a container is a running instance of it.",
                code=SampleDraft(code="docker run hello-world", language="bash"),
                citations=["S1"],
            )
        ],
        demo_segments=[
            DemoSegmentDraft(
                concept="Run a container", keyword="docker run",
                samples=[SampleDraft(code="$ docker run hello-world", language="bash")],
                narration="We type docker run hello-world and watch the output. " + "word " * 80,
                citations=["S1"],
            ),
            DemoSegmentDraft(
                concept="List containers", keyword="docker ps",
                samples=[SampleDraft(code="$ docker ps -a", language="bash")],
                narration="Now we list every container, including the one that exited. " + "word " * 80,
            ),
            DemoSegmentDraft(concept="", keyword="", samples=[], narration="nothing to type"),
        ],
        takeaways=["docker run starts a container from an image"],
        narration=[NarrationDraft(section=s, narration=f"Short {s}. " + "word " * 8, citations=["S1"]) for s in SHORT],
    ).model_dump_json()  # fmt: skip


def light_draft() -> str:
    """The old shape: talk on slides, one small demo."""
    return ScriptDraft(
        hook="Run containers.",
        concepts=[
            ConceptPointDraft(
                heading="Images and containers",
                explanation="An image is a template; a container is a running instance of it.",
                code=SampleDraft(code="docker run hello-world", language="bash"),
                citations=["S1"],
            )
        ],
        demo_samples=[SampleDraft(code="$ docker ps", language="bash")],
        takeaways=["Remember the key idea"],
        narration=[
            NarrationDraft(section="concept", narration="Long talk. " + "word " * 200, citations=["S1"]),
            NarrationDraft(section="demo", narration="Quick demo. " + "word " * 10),
            *[NarrationDraft(section=s, narration=f"Short {s}. " + "word " * 8) for s in ("title_card", "summary")],
        ],
    ).model_dump_json()


def sequence(*replies):
    calls = {"n": 0}

    def reply(_kwargs):
        calls["n"] += 1
        return replies[min(calls["n"], len(replies)) - 1]

    return reply


async def test_demo_heavy_lesson_has_one_screen_capture_shot_per_segment(docker_map, docker_plan):
    writer, fake = writer_for(heavy_draft())
    script = await writer.write(docker_plan.course, hello_lesson_id(docker_plan), docker_map)
    doc = script.document

    assert len(fake.calls) == 1  # target met: no revision request
    demos = [s for s in doc.sections if s.shot == "screen_capture"]
    assert [s.attrs["demo_id"] for s in demos] == ["demo_01", "demo_02"]
    assert [s.section for s in doc.sections[:3]] == ["title_card", "concept", "demo"]  # demo right after the concept
    assert demos[0].attrs["concept"] == "Run a container" and demos[0].attrs["keyword"] == "docker run"
    assert demos[0].samples[0].commands == ["docker run hello-world"]
    assert demos[1].samples[0].commands == ["docker ps -a"]
    assert demos[0].narration.startswith("We type docker run hello-world")  # narration over the typing
    assert demos[0].citations == ["S1"]
    assert doc.demo_ratio >= TARGET and doc.demo_ratio_target == TARGET
    share = doc.planned_demo_share  # recorded to 2 dp (Req 30.2)
    assert share is not None and share == round(share, 2) and abs(share - doc.demo_ratio) <= 0.005 + 1e-9
    assert doc.demo_policy == demo_policy(TARGET) and not doc.demo_revised
    assert demo_issues(doc, TARGET) == []
    assert any("demo segment 3 dropped" in w for w in doc.warnings)
    markers = [m for m in parse_section_markers(script.markdown) if m.section == "demo"]
    assert [m.attrs["demo_id"] for m in markers] == ["demo_01", "demo_02"]
    assert "NARRATE-OVER-DEMO" in fake.calls[0]["messages"][-1]["content"]


async def test_demo_light_draft_gets_exactly_one_rebalance_request(docker_map, docker_plan):
    writer, fake = writer_for(sequence(light_draft(), heavy_draft()))
    doc = (await writer.write(docker_plan.course, hello_lesson_id(docker_plan), docker_map)).document

    assert len(fake.calls) == 2
    second = fake.calls[1]["messages"]
    assert second[-2]["role"] == "assistant" and "Long talk." in second[-2]["content"]
    assert "talks more than it demonstrates" in second[-1]["content"]
    assert "never demonstrated" in second[-1]["content"]  # the concept command was not typed on camera
    assert doc.demo_revised and doc.demo_ratio >= TARGET
    assert sum(1 for s in doc.sections if s.shot == "screen_capture") == 2


async def test_rebalance_is_capped_at_one_call(docker_map, docker_plan):
    writer, fake = writer_for(light_draft())  # the model keeps answering demo-light
    doc = (await writer.write(docker_plan.course, hello_lesson_id(docker_plan), docker_map)).document
    assert len(fake.calls) == 2
    assert doc.demo_revised and doc.demo_ratio < TARGET
    assert any("after one revision" in w for w in doc.warnings)


async def test_balanced_emphasis_lowers_the_target(docker_map, docker_plan):
    writer, fake = writer_for(heavy_draft(), target=demo_ratio_for("balanced"))
    doc = (await writer.write(docker_plan.course, hello_lesson_id(docker_plan), docker_map)).document
    assert len(fake.calls) == 1 and doc.demo_ratio_target == 0.35


async def test_non_technical_lesson_keeps_slides() -> None:
    law = make_map(["Formation", "Validity", "Remedies"], LAW_CONCEPTS, name="Contract Law", domain="law")
    course = CurriculumEngine().generate_curriculum(law).course
    lesson = course.lessons[0]
    writer, fake = writer_for(heavy_draft())  # a misbehaving model sends demo segments anyway
    doc = (await writer.write(course, lesson.id, law)).document
    assert len(fake.calls) == 1
    assert not doc.technical and all(s.shot != "screen_capture" for s in doc.sections)
    assert all(not s.samples for s in doc.sections) and "demo_id" not in json.dumps([s.attrs for s in doc.sections])
    assert doc.demo_ratio_target is None and doc.demo_policy == "" and doc.demo_ratio == 0.0
    assert doc.planned_demo_share is None  # no Demo_Share target for non-Hands_On lessons (Req 30.8)
    assert 'leave "demo_segments" empty' in fake.calls[0]["messages"][-1]["content"]
    demo = next((s for s in doc.sections if s.section == "demo"), None)
    assert demo is None or demo.attrs.get("demo") == lesson.demo.kind  # the planned demo, not upgraded


async def test_physical_skill_never_gets_demo_segments() -> None:
    knife = make_map(
        ["Knife basics", "Cuts", "Kitchen practice"], KNIFE_CONCEPTS, name="Knife Skills", domain="trades",
        physical_skill=True,
    )
    course = CurriculumEngine().generate_curriculum(knife).course
    writer, fake = writer_for(heavy_draft())
    doc = (await writer.write(course, course.lessons[0].id, knife)).document
    assert len(fake.calls) == 1 and doc.physical_skill
    assert all(s.shot != "screen_capture" for s in doc.sections)


async def test_concept_command_must_be_demonstrated(docker_map, docker_plan):
    writer, _ = writer_for(heavy_draft())
    doc = (await writer.write(docker_plan.course, hello_lesson_id(docker_plan), docker_map)).document
    data = doc.model_dump(mode="json")
    concept = next(s for s in data["sections"] if s["section"] == "concept")
    concept["samples"].append(
        ScriptSample(kind="terminal", language="bash", code="$ docker images", commands=["docker images"]).model_dump()
    )
    changed = type(doc).model_validate(data)
    issues = demo_issues(changed, TARGET)
    assert issues and "`docker images`" in issues[0] and "never demonstrated" in issues[0]


def test_demo_emphasis_mapping():
    assert demo_ratio_for("demo_heavy") == 0.7  # video.demo_ratio_target default (Req 30.1)
    assert demo_ratio_for("demo_heavy", 0.8) == 0.8  # demo_heavy is the configured target
    assert demo_ratio_for("balanced") == 0.35
    assert demo_ratio_for("off") == 0.0
    assert demo_ratio_for(None, 0.5) == 0.5
    assert demo_ratio_for(0.4) == 0.4
    assert demo_ratio_for("louder", 0.6) == 0.6
    assert demo_policy(0.0) == "" and demo_policy(0.6).endswith("@0.60")


async def test_force_scripts_rewrites_only_scripts_of_another_demo_policy(tmp_path, docker_map, docker_plan):
    storage = LocalFileStorage(tmp_path)
    lesson_id = hello_lesson_id(docker_plan)
    writer, _ = writer_for(heavy_draft())
    script = await writer.write(docker_plan.course, lesson_id, docker_map)
    save_script_files(storage, "docker", lesson_id, script.markdown, script.document)
    assert not _demo_policy_stale(storage, "docker", lesson_id, TARGET)  # already demo-heavy: kept
    assert _demo_policy_stale(storage, "docker", lesson_id, 0.35)  # other policy: rewritten

    old = script.document.model_copy(update={"demo_policy": ""})  # written before narrate-over-demo
    save_script_files(storage, "docker", lesson_id, script.markdown, old)
    assert _demo_policy_stale(storage, "docker", lesson_id, TARGET)

    law = old.model_copy(update={"technical": False})
    save_script_files(storage, "docker", lesson_id, script.markdown, law)
    assert not _demo_policy_stale(storage, "docker", lesson_id, TARGET)  # non-technical: never forced
