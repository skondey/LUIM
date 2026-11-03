"""Targeted revision loop (paid-access task 18.15; Req 32.5, 32.6).

Offline: scripted re-planner, renderer and re-gate; real billing meter, caps and
usage tracker; local file storage; the course route through the API test env.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ddi_ai.billing.caps import CapLimits, CapService, InMemoryCostUsageStore
from ddi_ai.billing.ledger import InMemoryCreditLedger
from ddi_ai.billing.metering import BillingMeter, InMemoryRunBillingStore
from ddi_ai.cache.render_cache import RenderCache
from ddi_ai.llm.usage import UsageTracker
from ddi_ai.publisher.packager import QUALITY_FAILED, lesson_status_key, read_lesson_status
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.visuals.beats import Beat
from ddi_ai.visuals.gate import BeatFailure, VisualGateResult
from ddi_ai.visuals.planner import PlanBeat, PlanVisual, VisualPlan
from ddi_ai.visuals.revise import (
    ATTEMPTS_EXHAUSTED,
    PASSED,
    CostGate,
    PlannerReplanner,
    RenderKey,
    ReplanRequest,
    ReplanResult,
    RevisionError,
    apply_outcome,
    revise_lesson,
)

LID = "s01e01"
SLUG = "docker"
T0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
D = Decimal
BEATS = tuple(
    Beat(id=f"s1.b{i}", section_id="s1", sentences=(i - 1,), text=f"Sentence number {i} explains a part.")
    for i in (1, 2, 3)
)


def plan_beat(beat_id: str, vid: str, spec: str) -> PlanBeat:
    i = int(beat_id[-1]) - 1
    return PlanBeat(beat_id=beat_id, sentences=[i], demoable=False, reason="Explains the idea.",
                    visual=PlanVisual(visual_id=vid, type="flow", spec=spec), description="A flow.")  # fmt: skip


BASE_PLAN = VisualPlan(
    lesson_id=LID,
    cache_key="base-key",
    cost_usd=0.02,
    llm_calls=1,
    beats=[plan_beat(b.id, f"v{b.id[-1]}", f"spec {b.id}") for b in BEATS],
)
RENDERED = {"v1": "out/v1-old.png", "v2": "out/v2-old.png", "v3": "out/v3-old.png"}


def gate_result(*failing: str) -> VisualGateResult:
    return VisualGateResult(
        lesson_id=LID, beats=3, beats_on_screen=3 - len(failing), coverage_pct=None, longest_static_s=None,
        label_mismatches=0,
        failures=tuple(BeatFailure(b, 1.0, 2.0, "visual_on_screen", "Visual not on screen") for b in failing),
    )  # fmt: skip


class Replanner:
    """Re-plans the requested beats with fresh visual ids; records every request."""

    def __init__(self, cost: str = "0.01") -> None:
        self.requests: list[ReplanRequest] = []
        self.cost = D(cost)

    async def replan(self, request: ReplanRequest) -> ReplanResult:
        self.requests.append(request)
        beats = tuple(plan_beat(b, f"{b}-r{request.attempt}", f"spec {b} attempt {request.attempt}")
                      for b in request.failing)  # fmt: skip
        return ReplanResult(beats=beats, cost_usd=self.cost, llm_calls=1)


class Renderer:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, visual: PlanVisual) -> str:
        self.calls.append(visual.visual_id)
        return f"out/{visual.visual_id}.png"


class Regate:
    """Fails beat ``failing`` until call number ``pass_at`` (never when ``pass_at`` is None)."""

    def __init__(self, pass_at: int | None = None, failing: str = "s1.b2") -> None:
        self.pass_at = pass_at
        self.failing = failing
        self.seen: list[tuple[VisualPlan, dict[str, str]]] = []

    async def __call__(self, plan: VisualPlan, rendered):
        self.seen.append((plan, dict(rendered)))
        if self.pass_at is not None and len(self.seen) >= self.pass_at:
            return gate_result()
        return gate_result(self.failing)


async def revise(replanner=None, renderer=None, regate=None, *, gate=None, max_attempts=2, **kw):
    return await revise_lesson(
        lesson_id=LID, beats=BEATS, plan=BASE_PLAN, rendered=RENDERED,
        gate=gate if gate is not None else gate_result("s1.b2"),
        replanner=replanner or Replanner(), render=renderer or Renderer(), regate=regate or Regate(pass_at=1),
        max_attempts=max_attempts, **kw,
    )  # fmt: skip


# ------------------------------------------------------------------ targeted re-plan


async def test_only_failing_beats_are_replanned_and_passing_visuals_stay_pinned():
    replanner, renderer, regate = Replanner(), Renderer(), Regate(pass_at=1)
    result = await revise(replanner, renderer, regate)

    assert result.outcome == PASSED and result.passed and len(result.attempts) == 1
    (request,) = replanner.requests
    assert request.failing == ("s1.b2",)
    assert [pb.beat_id for pb in request.pinned] == ["s1.b1", "s1.b3"]
    assert request.pinned_visual_ids == {"v1", "v3"}
    assert [f.beat_id for f in request.gate_failures] == ["s1.b2"]

    # Only the failing beat's Visual is rendered; pinned outputs are the same stored objects.
    assert renderer.calls == ["s1.b2-r1"]
    assert result.rendered == {"v1": "out/v1-old.png", "v3": "out/v3-old.png", "s1.b2-r1": "out/s1.b2-r1.png"}
    assert regate.seen[0][1] == result.rendered
    b1, b2, b3 = result.plan.beats
    assert b1 == BASE_PLAN.beats[0] and b3 == BASE_PLAN.beats[2]
    assert b2.visual.visual_id == "s1.b2-r1"
    assert result.plan.cache == "new" and result.plan.cache_key not in ("", BASE_PLAN.cache_key)
    assert result.plan.llm_calls == 2 and result.cost_usd == D("0.01")
    assert result.qa["cache"] == {f"{LID}.visual_plan": "new", "v1": "reused", "v3": "reused", "s1.b2-r1": "new"}
    assert result.findings()[0].severity == "minor"  # passed after revision: informational only


async def test_gate_already_passing_does_nothing():
    replanner = Replanner()
    result = await revise(replanner, gate=gate_result())
    assert result.outcome == PASSED and result.attempts == () and replanner.requests == []
    assert result.rendered == RENDERED and result.findings() == []


async def test_render_cache_hit_is_reused_and_recorded(tmp_path):
    storage = LocalFileStorage(tmp_path / "storage")
    cache = RenderCache(storage)
    key = RenderKey(brand_kit_sha256="kit", visual_identity="id", resolution="1920x1080", reduced_motion=False,
                    pacing_fingerprint="pace", render_version=4)  # fmt: skip
    storage.save("out/cached.png", b"png")
    cache.put(key(plan_beat("s1.b2", "s1.b2-r1", "spec s1.b2 attempt 1").visual), "out/cached.png")
    renderer = Renderer()

    result = await revise(renderer=renderer, render_key=key, cache=cache)

    assert renderer.calls == []
    assert result.rendered["s1.b2-r1"] == "out/cached.png"
    assert result.attempts[0].reused == ("s1.b2-r1",) and result.attempts[0].rendered == ()
    assert result.qa["cache"]["s1.b2-r1"] == "reused"


async def test_replanner_must_not_reuse_a_pinned_visual_id():
    class Colliding(Replanner):
        async def replan(self, request):
            return ReplanResult(beats=(plan_beat("s1.b2", "v1", "spec other"),))

    with pytest.raises(RevisionError):
        await revise(Colliding())


# ------------------------------------------------------------------ attempt limit


async def test_stops_at_max_attempts_and_flags_for_human_review():
    replanner, regate = Replanner(), Regate(pass_at=None)
    result = await revise(replanner, regate=regate, max_attempts=2)

    assert result.outcome == ATTEMPTS_EXHAUSTED and not result.publishable and result.needs_human_review
    assert [r.attempt for r in replanner.requests] == [1, 2]
    assert [a.gate for a in result.attempts] == ["fail", "fail"]
    # Attempt 2 pins the same passing beats and re-plans the beat that still fails.
    assert replanner.requests[1].failing == ("s1.b2",)
    assert result.rendered["v1"] == "out/v1-old.png" and "s1.b2-r1" not in result.rendered
    (finding,) = result.findings()
    assert finding.severity == "major" and "attempts ran out" in finding.message and "s1.b2" in finding.message


async def test_stops_at_the_first_passing_attempt():
    replanner = Replanner()
    result = await revise(replanner, regate=Regate(pass_at=2), max_attempts=5)
    assert result.outcome == PASSED and len(result.attempts) == 2 and len(replanner.requests) == 2


async def test_zero_attempts_flags_without_replanning():
    replanner = Replanner()
    result = await revise(replanner, max_attempts=0)
    assert result.outcome == ATTEMPTS_EXHAUSTED and replanner.requests == [] and result.attempts == ()


@pytest.mark.parametrize("bad", [-1, 6, 1.5, "2", True])
async def test_invalid_max_attempts_is_refused(bad):
    with pytest.raises(RevisionError, match="visuals.max_revise_attempts"):
        await revise(max_attempts=bad)


# ------------------------------------------------------------------ cost limits


async def test_run_budget_stops_the_revision():
    budget = UsageTracker(ceiling_usd=D("0.05"), cost_usd=D("0.04"))
    replanner = Replanner()
    result = await revise(replanner, regate=Regate(pass_at=None), cost_gate=CostGate(budget=budget),
                          attempt_estimate_usd="0.02")  # fmt: skip
    assert result.outcome == "cost_limit:budget.per_run_ceiling_usd"
    assert result.cost_limit == "budget.per_run_ceiling_usd" and replanner.requests == []
    assert "cost limit" in result.findings()[0].message and "budget.per_run_ceiling_usd" in result.findings()[0].message


def _meter(limits: CapLimits) -> tuple[BillingMeter, uuid.UUID]:
    ledger = InMemoryCreditLedger(clock=lambda: T0)
    user = uuid.uuid4()
    ledger.grant(user, 1000)
    caps = CapService(InMemoryCostUsageStore(), limits, clock=lambda: T0)
    return BillingMeter(InMemoryRunBillingStore(ledger), caps, D("0.01"), clock=lambda: T0), user


async def test_program_builder_reservation_stops_the_revision():
    meter, user = _meter(CapLimits(gen_user=D("100"), gen_platform=D("1000")))
    run_id = uuid.uuid4()
    await meter.start_run(run_id, user, "0.02")  # 2 Credits reserved
    replanner = Replanner(cost="0.02")
    result = await revise(replanner, regate=Regate(pass_at=None), max_attempts=3,
                          cost_gate=CostGate(meter=meter, run_id=run_id))  # fmt: skip

    # Attempt 1 fits the reservation; attempt 2 would need more Credits.
    assert result.outcome == "cost_limit:program_builder_reservation"
    assert len(replanner.requests) == 1 and len(result.attempts) == 1
    run = await meter.store.get(run_id)
    assert run.actual_usd == D("0.02") and run.state == "paused"


async def test_monthly_cap_stops_the_revision_with_the_cap_named():
    meter, user = _meter(CapLimits(gen_user=D("0.03"), gen_platform=D("1000")))
    run_id = uuid.uuid4()
    await meter.start_run(run_id, user, "1.00")
    replanner = Replanner(cost="0.03")
    result = await revise(replanner, regate=Regate(pass_at=None), max_attempts=3,
                          cost_gate=CostGate(meter=meter, run_id=run_id))  # fmt: skip
    assert result.outcome == "cost_limit:billing.monthly_caps_usd.per_user"
    assert len(replanner.requests) == 1


async def test_caps_are_checked_for_runs_without_a_reservation():
    caps = CapService(InMemoryCostUsageStore(), CapLimits(gen_user=D("1")), clock=lambda: T0)  # platform unset
    replanner = Replanner()
    result = await revise(replanner, cost_gate=CostGate(caps=caps, user_id=uuid.uuid4()))
    assert result.outcome == "cost_limit:billing.monthly_caps_usd.platform" and replanner.requests == []


# ------------------------------------------------------------------ no synthesis


async def test_revision_makes_no_voice_synthesis_call(monkeypatch, tmp_path):
    from ddi_ai.voice_engine import quality_gate
    from ddi_ai.voice_engine.providers.base import VoiceProvider

    calls: list[str] = []

    async def forbidden(*_a, **_k):
        calls.append("synthesize")
        raise AssertionError("revision must not synthesize narration")

    for name in ("synthesize", "synthesize_stock"):
        monkeypatch.setattr(VoiceProvider, name, forbidden)
    monkeypatch.setattr(quality_gate, "synthesize_with_quality", forbidden)
    storage = LocalFileStorage(tmp_path / "storage")
    narration = f"courses/{SLUG}/narration/{LID}.mp3"
    storage.save(narration, b"ID3 narration bytes")

    result = await revise(regate=Regate(pass_at=2), max_attempts=2)

    assert result.passed and calls == []
    assert storage.read_bytes(narration) == b"ID3 narration bytes"


# ------------------------------------------------------------------ Visual_Planner adapter


async def test_planner_adapter_replans_failing_beats_with_pinned_context():
    from tests.visuals.test_planner import BEATS as PBEATS
    from tests.visuals.test_planner import DEMO_OK, DESCRIPTION, FACTS, SPEC_V2, beat, make_planner, plan_reply, reply

    replies = (plan_reply(), reply(beat("s1.b2", visual_id="demo1", spec=SPEC_V2, description=DESCRIPTION),
                                   beat("s1.b3", visual_id="demo1")))  # fmt: skip
    planner, fake, _ = make_planner(*replies)
    plan = await planner.plan(slug="", lesson_id=LID, beats=PBEATS, facts=FACTS, demos=(DEMO_OK,))
    pinned = (plan.beats[0],)
    assert pinned[0].visual.visual_id == "demo1"

    adapter = PlannerReplanner(planner, facts=FACTS, demos=(DEMO_OK,))
    request = ReplanRequest(lesson_id=LID, attempt=1, beats=tuple(PBEATS), failing=("s1.b2", "s1.b3"), pinned=pinned)
    result = await adapter.replan(request)

    assert len(fake.calls) == 2 and result.llm_calls == 1
    assert "pinned" in str(fake.calls[-1])
    assert [pb.beat_id for pb in result.beats] == ["s1.b2", "s1.b3"]
    vids = {pb.visual.visual_id for pb in result.beats if pb.visual is not None}
    assert vids and "demo1" not in vids  # renamed away from the pinned Visual's id


# ------------------------------------------------------------------ Custom_Course marking


async def test_failed_custom_course_lesson_is_marked_quality_failed(tmp_path):
    storage = LocalFileStorage(tmp_path / "storage")
    manifest_key = f"courses/{SLUG}/package/course.json"
    storage.save(manifest_key, json.dumps({
        "seasons": [{"lessons": [{"id": LID, "video": "learner/videos/s01e01.mp4"},
                                 {"id": "s01e02", "video": "learner/videos/s01e02.mp4"}]}],
        "review_flags": [],
    }).encode())  # fmt: skip

    result = await revise(regate=Regate(pass_at=None), max_attempts=1)
    record = apply_outcome(result, storage, SLUG, custom_course=True)

    assert record["status"] == QUALITY_FAILED and record["outcome"] == ATTEMPTS_EXHAUSTED
    assert record["failing_beats"] == ["s1.b2"]
    assert set(read_lesson_status(storage, SLUG)) == {LID}
    lessons = json.loads(storage.read_bytes(manifest_key))["seasons"][0]["lessons"]
    assert lessons[0]["status"] == QUALITY_FAILED and lessons[0]["available"] is False and lessons[0]["video"] is None
    assert "status" not in lessons[1] and lessons[1]["video"] == "learner/videos/s01e02.mp4"

    # A later pass clears the mark; Catalogue courses are never marked.
    passed = await revise(regate=Regate(pass_at=1))
    assert apply_outcome(passed, storage, SLUG, custom_course=True) is None
    assert read_lesson_status(storage, SLUG) == {}
    assert apply_outcome(result, storage, "other-course", custom_course=False) is None
    assert not storage.exists(lesson_status_key("other-course"))


# ------------------------------------------------------------------ course route


FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"


def test_courses_route_shows_quality_failed_lesson_as_unavailable(tmp_path):
    pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")
    from ddi_ai.access.model import Entitlement, Scope
    from ddi_ai.agents.research_models import TopicMap
    from ddi_ai.curriculum.engine import CurriculumEngine
    from ddi_ai.publisher.packager import mark_lesson_quality_failed
    from tests.unit.api_helpers import build_env

    env = build_env(tmp_path)
    course = CurriculumEngine().generate_curriculum(TopicMap.from_json(FIXTURE.read_bytes())).course
    base = f"courses/{course.slug}"
    env.storage.save(f"{base}/spec/course.json", course.to_json().encode())
    failed_id, ok_id = course.lessons[0].id, course.lessons[1].id
    for lid in (failed_id, ok_id):
        env.storage.save(f"{base}/videos/{lid}.mp4", b"\x00\x00\x00\x18ftypmp42")
    mark_lesson_quality_failed(env.storage, course.slug, failed_id, outcome="cost_limit:budget.per_run_ceiling_usd")

    class Entitled:
        async def active(self, user_id, now):
            return [Entitlement(Scope.course(course.slug))]

    env.client.app.state.access_gate.entitlements = Entitled()
    learner = env.add_user("learner@example.com", "student")
    h = env.auth(learner, "student")

    r = env.client.get(f"/api/courses/{course.slug}", headers=h)
    assert r.status_code == 200, r.text
    availability = r.json()["lesson_availability"]
    assert availability[failed_id]["available"] is False and availability[failed_id]["status"] == QUALITY_FAILED
    assert "failed quality checks" in availability[failed_id]["message"]
    assert availability[ok_id] == {"available": True, "status": "available"}
    assert all(v["available"] for lid, v in availability.items() if lid != failed_id)

    # Playback: the failed lesson is refused to the Learner; the other lessons stay available.
    blocked = env.client.get(f"/api/courses/{course.slug}/files/videos/{failed_id}.mp4", headers=h,
                             follow_redirects=False)  # fmt: skip
    assert blocked.status_code == 409
    ok = env.client.get(f"/api/courses/{course.slug}/files/videos/{ok_id}.mp4", headers=h, follow_redirects=False)
    assert ok.status_code == 307

    # Authors still reach it for review.
    author = env.add_user("author@example.com", "lecturer")
    r = env.client.get(f"/api/courses/{course.slug}/files/videos/{failed_id}.mp4", headers=env.auth(author),
                       follow_redirects=False)  # fmt: skip
    assert r.status_code == 307
