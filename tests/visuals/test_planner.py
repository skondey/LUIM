"""Unit tests for the Visual_Planner (task 18.4). Offline: scripted fake LLM behind the real client."""

from __future__ import annotations

import json

import pytest

from ddi_ai.config.loader import load_config
from ddi_ai.llm import LLMClient
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.video_pipeline.captions import split_sentences
from ddi_ai.visuals.beats import Beat
from ddi_ai.visuals.planner import (
    MAX_REASON_CHARS,
    BeatVisual,
    RecordedDemo,
    ResearchFact,
    VisualPlanner,
    description_ok,
    differs,
    match_demo,
    one_sentence,
)
from ddi_ai.visuals.spec import parse

BEATS = [
    Beat(id="s1.b1", section_id="s1", sentences=(0,), text="Run docker ps to list the running containers."),
    Beat(id="s1.b2", section_id="s1", sentences=(1,), text="The Docker client sends commands to the daemon."),
    Beat(id="s1.b3", section_id="s1", sentences=(2,), text="The daemon then manages every container."),
]
DEMO_OK = RecordedDemo(segment_id="cast-01", command="$ docker ps", output="CONTAINER ID   IMAGE", duration_s=4.2)
DEMO_FAILED = RecordedDemo(segment_id="cast-01", command="docker ps", exit_status=1, output="error", duration_s=3.0)
FACTS = [ResearchFact(id="f1", text="The Docker daemon manages images and containers.")]

SPEC_V1 = """\
visual flow v1
category cmd "docker ps"
node ps : cmd "docker ps"
node list : cmd "running containers"
edge ps -> list "list"
step show ps at s1.b1:1
step show list at s1.b1:6
"""
SPEC_V2 = """\
visual architecture v2 "Docker client"
category tool "client"
category service "daemon"
node cli : tool "Docker client"
node daemon : service "daemon"
edge cli -> daemon "sends commands"
step show cli at s1.b2:1
step show daemon at s1.b2:7
step highlight daemon at s1.b3:3
"""
SPEC_V2_NO_B3_STEP = "\n".join(SPEC_V2.splitlines()[:-1]) + "\n"
SPEC_V2_INVALID = SPEC_V2.replace('node daemon : service "daemon"', 'node daemon : nosuch "daemon"')
DESCRIPTION = "The client category sends commands to the daemon category."


def beat(beat_id, **kw):
    return {"beat_id": beat_id, "reason": "Explains the idea.", **kw}


def reply(*beats):
    return json.dumps({"beats": list(beats)})


def plan_reply(b2_spec=SPEC_V2, b2_description=DESCRIPTION, b3=None):
    return reply(
        beat("s1.b1", demoable=True, reason="The beat narrates running docker ps.", command="docker ps",
             segment_id="cast-01", visual_id="demo1", spec=SPEC_V1, description="A docker ps command lists running containers."),
        beat("s1.b2", visual_id="v2", spec=b2_spec, description=b2_description),
        b3 or beat("s1.b3", visual_id="v2"),
    )


class ScriptedLLM:
    """Async stand-in for litellm.acompletion returning queued replies and recording each call."""

    def __init__(self, *replies: str):
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "choices": [{"message": {"role": "assistant", "content": self.replies.pop(0)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 30},
        }


async def _no_sleep(_d: float) -> None:
    return None


def make_planner(*replies: str, storage=None) -> tuple[VisualPlanner, ScriptedLLM, LLMClient]:
    cfg = load_config("test", env={"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef"})
    fake = ScriptedLLM(*replies)
    llm = LLMClient(cfg, fake, sleep=_no_sleep)
    return VisualPlanner(llm, storage, brand_kit_sha256="kit-sha", brand_facts=("Desert Diamond",)), fake, llm


async def run(planner, demos=(DEMO_OK,), slug="docker"):
    return await planner.plan(slug=slug, lesson_id="s01e01", beats=BEATS, facts=FACTS, demos=demos)


# ------------------------------------------------------------------- valid plan


async def test_valid_plan_maps_every_beat_and_converts_to_timeline(tmp_path):
    planner, fake, llm = make_planner(plan_reply(), storage=LocalFileStorage(tmp_path))
    plan = await run(planner)

    assert len(fake.calls) == 1 and plan.llm_calls == 1 and plan.cache == "new"
    assert plan.failures == [] and plan.demo_fallbacks == [] and plan.label_mismatches == []
    b1, b2, b3 = plan.beats
    assert b1.demoable and b1.visual.type == "demo"
    assert b1.visual.demo_ref.segment_id == "cast-01" and b1.visual.demo_ref.end_s == pytest.approx(4.2)
    assert b1.description is None
    assert b2.visual.type == b3.visual.type == "architecture"
    assert b2.visual.visual_id == b3.visual.visual_id == "v2"
    assert b2.description == b3.description == DESCRIPTION
    for b in plan.beats:
        assert len(split_sentences(b.reason)) == 1 and len(b.reason) <= MAX_REASON_CHARS
    assert plan.cost_usd == pytest.approx(float(llm.usage.cost_usd), abs=1e-6)
    assert (tmp_path / "courses/docker/qa/s01e01.visual_plan.json").is_file()

    timeline = plan.to_timeline(BEATS)
    assert [(b.beat_id, b.visual_id, b.sentences) for b in timeline.beats] == [
        ("s1.b1", "demo1", (0,)), ("s1.b2", "v2", (1,)), ("s1.b3", "v2", (2,))
    ]
    assert [(v.visual_id, v.visual_type) for v in timeline.visuals] == [("demo1", "demo"), ("v2", "architecture")]
    assert len(timeline.visuals[1].steps) == 3


def test_reason_is_one_sentence_of_at_most_200_chars():
    long = "The beat narrates " + "a very long command line " * 20 + "here. A second sentence."
    out = one_sentence(long)
    assert len(out) <= MAX_REASON_CHARS and len(split_sentences(out)) == 1 and out.endswith(".")
    assert one_sentence("Runs docker ps. Then more.") == "Runs docker ps."


# ------------------------------------------------------------------- regeneration


async def test_invalid_spec_is_regenerated_once_with_the_error_fed_back():
    fixed = reply(beat("s1.b2", visual_id="v2", spec=SPEC_V2, description=DESCRIPTION))
    planner, fake, _ = make_planner(plan_reply(b2_spec=SPEC_V2_INVALID), fixed)
    plan = await run(planner, slug="")

    assert len(fake.calls) == 2 and plan.llm_calls == 2
    feedback = fake.calls[1]["messages"][-1]["content"]
    assert "undefined_category" in feedback and "s1.b2" in feedback
    assert plan.failures == []
    assert plan.beats[1].visual.visual_id == plan.beats[2].visual.visual_id == "v2"


async def test_spec_still_invalid_after_regeneration_is_recorded_per_beat():
    still_bad = reply(beat("s1.b2", visual_id="v2", spec=SPEC_V2_INVALID, description=DESCRIPTION))
    planner, fake, _ = make_planner(plan_reply(b2_spec=SPEC_V2_INVALID), still_bad)
    plan = await run(planner, slug="")

    assert len(fake.calls) == 2  # regenerated at most once
    assert {(f.beat_id, f.reason) for f in plan.failures} == {
        ("s1.b2", "spec_invalid_after_regeneration"),
        ("s1.b3", "spec_invalid_after_regeneration"),
    }
    assert plan.beats[0].visual is not None
    assert plan.beats[1].visual is None and plan.beats[2].visual is None
    assert [b.beat_id for b in plan.to_timeline(BEATS).beats] == ["s1.b1"]


# ------------------------------------------------------------------- demos


async def test_failed_demo_falls_back_to_diagram_and_is_recorded():
    planner, _, _ = make_planner(plan_reply())
    plan = await run(planner, demos=(DEMO_FAILED,), slug="")

    b1 = plan.beats[0]
    assert b1.demoable and b1.visual.type == "flow" and b1.visual.demo_ref is None
    assert b1.visual.spec and "docker ps" in b1.visual.spec
    assert [(f.beat_id, f.command, f.failure) for f in plan.demo_fallbacks] == [
        ("s1.b1", "docker ps", "outcome_mismatch")
    ]
    assert plan.failures == []


def test_demo_matching_uses_normalised_tokens_and_never_invents_a_segment():
    assert match_demo("Docker  PS", None, [DEMO_OK]) == (DEMO_OK, None)
    assert match_demo("docker images", "cast-01", [DEMO_OK]) == (None, "recording_failure")
    timed_out = RecordedDemo(segment_id="cast-02", command="docker ps", duration_s=60.0, timed_out=True)
    assert match_demo("docker ps", "cast-02", [timed_out]) == (None, "timeout")
    empty = RecordedDemo(segment_id="cast-03", command="docker ps", duration_s=0.0)
    assert match_demo("docker ps", None, [empty]) == (None, "recording_failure")


# ------------------------------------------------------------------- cache


async def test_second_call_with_unchanged_inputs_reuses_the_cached_plan(tmp_path):
    planner, fake, _ = make_planner(plan_reply(), storage=LocalFileStorage(tmp_path))
    first = await run(planner)
    second = await run(planner)

    assert len(fake.calls) == 1
    assert first.cache == "new" and second.cache == "reused"
    assert second.cost_usd == 0.0 and second.llm_calls == 0
    assert second.beats == first.beats and second.cache_key == first.cache_key


# ------------------------------------------------------------------- differs rule


def test_differs_rule():
    model = parse(SPEC_V2)
    no_b3 = parse(SPEC_V2_NO_B3_STEP)
    demo = BeatVisual("s1.b1", "d1", "demo", demo=("cast-01", 0.0, 4.2))
    assert differs(demo, BeatVisual("s1.b2", "v2", "architecture", model=model))  # type differs
    assert not differs(demo, BeatVisual("s1.b2", "d1", "demo", demo=("cast-01", 0.0, 4.2)))  # same segment
    assert differs(demo, BeatVisual("s1.b2", "d2", "demo", demo=("cast-02", 0.0, 3.0)))  # other segment
    prev = BeatVisual("s1.b2", "v2", "architecture", model=model)
    assert differs(prev, BeatVisual("s1.b3", "v2", "architecture", model=model))  # new step in s1.b3
    prev = BeatVisual("s1.b2", "v2", "architecture", model=no_b3)
    assert not differs(prev, BeatVisual("s1.b3", "v2", "architecture", model=no_b3))  # reuse, no new step


async def test_reuse_without_new_build_step_is_regenerated():
    fixed = reply(beat("s1.b3", visual_id="v2", spec=SPEC_V2))
    planner, fake, _ = make_planner(plan_reply(b2_spec=SPEC_V2_NO_B3_STEP), fixed)
    plan = await run(planner, slug="")

    assert len(fake.calls) == 2
    assert "no new Build_Step" in fake.calls[1]["messages"][-1]["content"]
    assert plan.failures == []


async def test_reuse_without_new_build_step_after_regeneration_is_a_failure():
    planner, _, _ = make_planner(plan_reply(b2_spec=SPEC_V2_NO_B3_STEP), reply(beat("s1.b3", visual_id="v2")))
    plan = await run(planner, slug="")
    assert [(f.beat_id, f.reason) for f in plan.failures] == [("s1.b3", "not_different_from_previous")]


# ------------------------------------------------------------------- labels and descriptions


async def test_label_without_source_is_recorded():
    spec = SPEC_V2.replace('"Docker client"\ncategory', '"Container orchestration"\ncategory', 1)
    planner, _, _ = make_planner(plan_reply(b2_spec=spec))
    plan = await run(planner, slug="")
    assert [(m.label, m.visual_id, m.beat_id) for m in plan.label_mismatches] == [
        ("Container orchestration", "v2", "s1.b2")
    ]


async def test_description_names_every_category():
    planner, _, _ = make_planner(plan_reply(b2_description="It shows how the parts connect."))
    plan = await run(planner, slug="")
    text = plan.beats[1].description
    model = parse(plan.beats[1].visual.spec)
    assert text and text != "It shows how the parts connect."
    assert 1 <= len(split_sentences(text)) <= 3
    assert description_ok(text, model)
    assert "client" in text and "daemon" in text and "sends commands" in text
