"""Property 29: Targeted revision (task 18.16).

A lesson of 1-5 beats starts with a generated non-empty set of failing beats.
The re-gate after attempt *k* reports a generated set of failing beats (empty =
the Visual_Gate passes). With a scripted re-planner (fresh visual ids per
attempt), a renderer that writes into an in-memory object store and every voice
synthesis entry point patched to record calls, each run must:

* re-plan and re-render exactly the Visuals of the beats failing before each attempt;
* reuse the pinned (passing) beats' rendered outputs unchanged, byte for byte;
* make zero voice synthesis calls;
* stop at the first passing attempt, or after ``max_attempts`` attempts.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from unittest.mock import patch

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.visuals.beats import Beat
from ddi_ai.visuals.gate import BeatFailure, VisualGateResult
from ddi_ai.visuals.planner import PlanBeat, PlanVisual, VisualPlan
from ddi_ai.visuals.revise import ATTEMPTS_EXHAUSTED, PASSED, ReplanRequest, ReplanResult, revise_lesson
from ddi_ai.voice_engine import quality_gate
from ddi_ai.voice_engine.providers.base import VoiceProvider

LID = "s01e01"


def _beats(n: int) -> tuple[Beat, ...]:
    return tuple(Beat(id=f"b{i}", section_id="s1", sentences=(i,), text=f"Sentence {i} explains a part.")
                 for i in range(n))  # fmt: skip


def _plan_beat(beat_id: str, vid: str, spec: str) -> PlanBeat:
    i = int(beat_id[1:])
    return PlanBeat(beat_id=beat_id, sentences=[i], demoable=False, reason="Explains the idea.",
                    visual=PlanVisual(visual_id=vid, type="flow", spec=spec), description="A flow.")  # fmt: skip


def _gate(n: int, failing: frozenset[int]) -> VisualGateResult:
    return VisualGateResult(
        lesson_id=LID, beats=n, beats_on_screen=n - len(failing), coverage_pct=None, longest_static_s=None,
        label_mismatches=0,
        failures=tuple(BeatFailure(f"b{i}", 1.0, 2.0, "visual_on_screen", "Visual not on screen")
                       for i in sorted(failing)),
    )  # fmt: skip


class Replanner:
    """Re-plans exactly the requested beats with visual ids unique to the attempt."""

    def __init__(self) -> None:
        self.requests: list[ReplanRequest] = []

    async def replan(self, request: ReplanRequest) -> ReplanResult:
        self.requests.append(request)
        k = request.attempt
        return ReplanResult(
            beats=tuple(_plan_beat(b, f"{b}-r{k}", f"spec {b} attempt {k}") for b in request.failing),
            cost_usd=0, llm_calls=1,
        )  # fmt: skip


@dataclass
class Renderer:
    """Writes each rendered Visual into ``store``; records overwrites instead of raising (revise catches errors)."""

    store: dict[str, bytes]
    replanner: Replanner
    calls: list[tuple[int, str]] = field(default_factory=list)
    overwrites: list[str] = field(default_factory=list)

    def __call__(self, visual: PlanVisual) -> str:
        self.calls.append((len(self.replanner.requests), visual.visual_id))
        key = f"out/{visual.visual_id}.png"
        if key in self.store:
            self.overwrites.append(key)
        self.store[key] = f"png {visual.visual_id}".encode()
        return key


@dataclass
class Regate:
    n: int
    script: list[frozenset[int]]
    seen: list[tuple[VisualPlan, dict[str, str], dict[str, bytes]]] = field(default_factory=list)
    store: dict[str, bytes] = field(default_factory=dict)

    async def __call__(self, plan: VisualPlan, rendered) -> VisualGateResult:
        self.seen.append((plan, dict(rendered), dict(self.store)))
        return _gate(self.n, self.script[len(self.seen) - 1])


@st.composite
def scenarios(draw: st.DrawFn) -> tuple[int, frozenset[int], list[frozenset[int]], int]:
    n = draw(st.integers(min_value=1, max_value=5))
    subset = st.frozensets(st.integers(min_value=0, max_value=n - 1))
    initial = draw(st.frozensets(st.integers(min_value=0, max_value=n - 1), min_size=1))
    script = draw(st.lists(subset, min_size=5, max_size=5))
    return n, initial, script, draw(st.integers(min_value=0, max_value=5))


# Feature: paid-access-security-and-assistant, Property 29: Targeted revision
@settings(max_examples=100, deadline=None)
@given(scenario=scenarios())
def test_revision_replans_only_failing_beats_and_stops_at_pass_or_limit(scenario) -> None:
    """**Validates: Requirements 32.5**"""
    n, initial, script, max_attempts = scenario
    beats = _beats(n)
    base = VisualPlan(lesson_id=LID, cache_key="base-key", cost_usd=0.02, llm_calls=1,
                      beats=[_plan_beat(b.id, f"v{i}", f"spec {b.id}") for i, b in enumerate(beats)])  # fmt: skip
    rendered = {f"v{i}": f"out/v{i}-old.png" for i in range(n)}
    store = {key: f"old png {vid}".encode() for vid, key in rendered.items()}
    original = dict(store)

    replanner = Replanner()
    renderer = Renderer(store, replanner)
    regate = Regate(n, script, store=store)
    synth_calls: list[str] = []

    async def no_synthesis(*_a, **_k):
        synth_calls.append("synthesize")
        raise RuntimeError("revision must not synthesize narration")

    with patch.object(VoiceProvider, "synthesize", no_synthesis), \
            patch.object(VoiceProvider, "synthesize_stock", no_synthesis), \
            patch.object(quality_gate, "synthesize_with_quality", no_synthesis):  # fmt: skip
        result = asyncio.run(revise_lesson(
            lesson_id=LID, beats=beats, plan=base, rendered=rendered, gate=_gate(n, initial),
            replanner=replanner, render=renderer, regate=regate, max_attempts=max_attempts,
        ))  # fmt: skip

    # Reference: the failing set before each attempt, and where the loop stops.
    before = [initial]
    for k in range(1, max_attempts + 1):
        after = script[k - 1]
        if not after:
            break
        before.append(after)
    attempts = min(len(before), max_attempts) if max_attempts else 0
    passed = attempts > 0 and not script[attempts - 1]
    assert len(result.attempts) == len(replanner.requests) == len(regate.seen) == attempts
    assert result.outcome == (PASSED if passed else ATTEMPTS_EXHAUSTED)
    assert result.gate.passed == passed

    assert synth_calls == []  # zero voice synthesis calls
    assert renderer.overwrites == [] and not any(a.render_errors for a in result.attempts)

    prev_plan, prev_rendered = base, dict(rendered)
    for k in range(1, attempts + 1):
        failing = tuple(f"b{i}" for i in sorted(before[k - 1]))
        request = replanner.requests[k - 1]
        assert request.attempt == k and request.failing == failing
        assert [pb.beat_id for pb in request.pinned] == [b.id for b in beats if b.id not in failing]

        # Exactly the failing beats' Visuals are re-rendered in this attempt.
        rendered_now = [vid for attempt, vid in renderer.calls if attempt == k]
        assert sorted(rendered_now) == sorted(f"{b}-r{k}" for b in failing)
        assert set(result.attempts[k - 1].rendered) == set(rendered_now)

        plan_k, rendered_k, store_k = regate.seen[k - 1]
        for old, new in zip(prev_plan.beats, plan_k.beats, strict=True):
            if old.beat_id in failing:
                assert new.visual is not None and new.visual.visual_id == f"{old.beat_id}-r{k}"
            else:  # pinned: same plan entry, same stored output, same bytes
                assert new == old
                vid = old.visual.visual_id
                assert rendered_k[vid] == prev_rendered[vid]
                assert store_k[rendered_k[vid]] == store[prev_rendered[vid]]
        assert set(rendered_k) == {pb.visual.visual_id for pb in plan_k.beats if pb.visual is not None}
        prev_plan, prev_rendered = plan_k, rendered_k

    # Beats never re-planned keep their original Visual, output key and bytes.
    replanned = {f"b{i}" for s in before[:attempts] for i in s}
    for i, b in enumerate(beats):
        if b.id not in replanned:
            assert result.plan.beats[i] == base.beats[i]
            assert result.rendered[f"v{i}"] == rendered[f"v{i}"]
            assert store[rendered[f"v{i}"]] == original[rendered[f"v{i}"]]
    assert result.rendered == prev_rendered
