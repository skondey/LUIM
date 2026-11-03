"""Property 14: Schedule synchronisation and static limit (task 18.9; Req 29.4-29.7).

Generates valid Visual_Plans on generated narration timelines: 1-8 sentences
with pauses and long sentences, word timings (some alignments missing) or
sentence timings only, beats of 1-3 consecutive sentences, diagram Visuals
that may be reused by consecutive beats (each reusing beat adds a Build_Step at
its first word, as Req 29.3 requires) or come back later, fresh demo segments,
extra Build_Steps on random words, and any ``max_static_interval_s`` from 2 s
to 20 s. Expected times are computed here from the generated timings plus the
dwell holds the schedule reports (a hold delays all later narration).
"""

from __future__ import annotations

from dataclasses import dataclass

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.config.schema import VisualsSection
from ddi_ai.pacing.profile import resolve_pace
from ddi_ai.visuals.spec.model import STEP_ACTIONS, BuildStep
from ddi_ai.visuals.timeline import (
    PlannedBeat,
    PlannedVisual,
    Schedule,
    TimelinePlan,
    long_card_spans,
    schedule,
    static_intervals,
)
from ddi_ai.voice_engine.narration import NarrationTimeline, SentenceTiming, WordStart

SR = 1000  # samples per second: sample counts read as milliseconds
PACE = resolve_pace()
TOL = 0.25  # Req 29.4 / 29.7
EPS = 1e-6
DIAGRAMS = ("v1", "v2", "v3")
TARGETS = ("a", "b", "c")


@dataclass(frozen=True)
class Case:
    plan: TimelinePlan
    narration: NarrationTimeline
    visuals: VisualsSection


# --- strategies ---------------------------------------------------------------------------


@st.composite
def _cases(draw: st.DrawFn) -> Case:
    source = draw(st.sampled_from(["word", "sentence"]))
    sentences: list[SentenceTiming] = []
    words: list[WordStart] = []
    t = draw(st.integers(min_value=0, max_value=1500))
    for i in range(draw(st.integers(min_value=1, max_value=8))):
        if i:
            t += draw(st.integers(min_value=0, max_value=2500))  # pause before the sentence
        n = draw(st.integers(min_value=1, max_value=6))
        dur = draw(st.integers(min_value=200, max_value=25_000))
        sentences.append(SentenceTiming(i, "intro", " ".join(f"w{k}" for k in range(n)), n, t, t + dur, SR))
        if source == "word":
            for k in range(n):
                if draw(st.integers(min_value=0, max_value=9)):  # ~10 % of alignments missing
                    words.append(WordStart(i, k, f"w{k}", t + k * dur // n, SR))
        t += dur
    narration = NarrationTimeline(SR, t + draw(st.integers(min_value=0, max_value=1000)), (), tuple(sentences),
                                  tuple(words), (), source)  # type: ignore[arg-type]  # fmt: skip

    # Beats: consecutive groups of 1-3 sentences.
    groups: list[tuple[int, ...]] = []
    i = 0
    while i < len(sentences):
        size = draw(st.integers(min_value=1, max_value=3))
        groups.append(tuple(range(i, min(i + size, len(sentences)))))
        i += size

    beats: list[PlannedBeat] = []
    demos: list[str] = []
    for b, group in enumerate(groups):
        pick = draw(st.sampled_from((*DIAGRAMS, "demo")))
        if pick == "demo":
            pick = f"d{len(demos)}"  # a fresh segment: a demo is never reused by the next beat
            demos.append(pick)
        beats.append(PlannedBeat(f"b{b}", group, pick))

    steps: dict[str, list[BuildStep]] = {v: [] for v in DIAGRAMS}
    for b, beat in enumerate(beats):
        if beat.visual_id not in steps:
            continue
        n_words = sum(sentences[s].words for s in beat.sentences)
        anchors = draw(st.lists(st.integers(min_value=0, max_value=n_words - 1), max_size=2))
        if b and beats[b - 1].visual_id == beat.visual_id:
            anchors.append(0)  # Req 29.3: a reused Visual adds a Build_Step in the new beat
        for w in sorted(anchors):
            action = draw(st.sampled_from(STEP_ACTIONS))
            steps[beat.visual_id].append(BuildStep(action, draw(st.sampled_from(TARGETS)), beat.beat_id, w))

    visuals: list[PlannedVisual] = []
    for vid in DIAGRAMS:
        labels = tuple(draw(st.lists(st.sampled_from(["Alpha", "Beta service", "Gamma store", "Delta"]),
                                     min_size=1, max_size=4)))  # fmt: skip
        visuals.append(PlannedVisual(vid, "flow", tuple(steps[vid]), labels, TARGETS))
    visuals.extend(PlannedVisual.demo(d) for d in demos)

    config = VisualsSection(
        max_static_interval_s=draw(st.integers(min_value=20, max_value=200)) / 10,
        reduced_motion=draw(st.booleans()),
    )
    return Case(TimelinePlan(tuple(beats), tuple(visuals)), narration, config)


# --- reference timing ---------------------------------------------------------------------


def _anchor(case: Case, beat: PlannedBeat, word_index: int) -> float:
    """Narration time of a beat word: its word timing, else the start of its sentence (Req 29.7)."""
    by_index = {s.index: s for s in case.narration.sentences}
    word_at = {(w.sentence_index, w.index): w.start for w in case.narration.words}
    remaining = word_index
    for idx in beat.sentences:
        s = by_index[idx]
        if remaining < s.words:
            if case.narration.timing_source == "word" and (idx, remaining) in word_at:
                return word_at[(idx, remaining)]
            return s.start
        remaining -= s.words
    raise AssertionError("anchor past the beat")


def _video(sched: Schedule, t: float, *, end: bool = False) -> float:
    """Video time of narration time ``t``: every earlier hold delays it (a hold at ``t`` follows an end)."""
    def before(at: float) -> bool:
        return at < t - EPS if end else at <= t + EPS

    return t + sum(h.seconds for h in sched.holds if before(h.narration_at_s))


# --- property -----------------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 14: Schedule synchronisation and static limit
@settings(max_examples=150, deadline=None)
@given(case=_cases())
def test_schedule_synchronisation_and_static_limit(case: Case) -> None:
    """**Validates: Requirements 29.4, 29.5, 29.6, 29.7**"""
    sched = schedule(case.plan, case.narration, PACE, visuals=case.visuals)
    beats = case.plan.beats
    max_s = case.visuals.max_static_interval_s
    assert sched.max_static_interval_s == max_s
    assert sched.issues == ()

    # Req 29.4: a Visual change within ±250 ms of every beat's first word.
    for b, beat in enumerate(beats):
        first = _video(sched, _anchor(case, beat, 0))
        if b == 0 or beats[b - 1].visual_id != beat.visual_id:
            change = [e.t for e in sched.events if e.kind == "visual_appear" and e.visual_id == beat.visual_id]
        else:
            change = [min(e.t for e in sched.events if e.kind == "build_step" and e.beat_id == beat.beat_id)]
        assert any(abs(t - first) <= TOL for t in change), (beat.beat_id, first, change)

    # Req 29.7: every Build_Step at its anchor word (or anchor sentence), each rendered once.
    rendered = [e for e in sched.events if e.kind == "build_step"]
    planned = [(v.visual_id, s) for v in case.plan.visuals for s in v.steps]
    assert len(rendered) == len(planned)
    by_id = {b.beat_id: b for b in beats}
    for vid, step in planned:
        want = _video(sched, _anchor(case, by_id[step.beat_id], step.word_index))
        match = next(
            (e for e in rendered if (e.visual_id, e.beat_id, e.target, e.action) == (vid, step.beat_id, step.target,
             step.action) and abs(e.t - want) <= TOL),
            None,
        )  # fmt: skip
        assert match is not None, (vid, step, want)
        rendered.remove(match)

    # Narrated_Span: first word of the first beat to the end of the last beat's narration.
    start = _video(sched, _anchor(case, beats[0], 0))
    by_index = {s.index: s for s in case.narration.sentences}
    end = _video(sched, by_index[beats[-1].sentences[-1]].end, end=True)
    assert abs(sched.narrated_span[0] - start) <= EPS and abs(sched.narrated_span[1] - end) <= EPS

    # Req 29.5: no Static_Interval longer than the limit (to 0.1 s).
    intervals = static_intervals(sched.events, sched.narrated_span)
    assert intervals and all(i.length_s <= max_s for i in intervals), [i.to_dict() for i in intervals]
    assert sched.static_violations() == ()

    # Req 29.6: the Visual_Region shows a Visual or demo over the whole Narrated_Span (no blank or card span).
    spans = sorted(sched.spans, key=lambda s: s.start)
    assert all(s.kind in ("visual", "demo") for s in spans)
    assert spans[0].start <= start + EPS and spans[-1].end >= end - EPS
    assert all(b.start <= a.end + EPS for a, b in zip(spans, spans[1:]))
    assert long_card_spans(sched.spans, sched.narrated_span, max_s) == ()
