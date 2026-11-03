"""Property 28: Visual_Gate evaluation (task 18.12).

Generated lessons have 1-4 Explanation_Beats laid out on a fixed grid (beat
``i`` is narrated from ``12 i`` to ``12 i + 8`` s, with 4 s of silence before
the next beat) so a small reference model can say exactly which beats break
which condition of Req 32.2. Each beat may carry any mix of defects:

* on-screen defects (Req 32.1): the Visual appears more than 250 ms late, leaves
  before the beat's last word, has a 1 s gap, the render shows another Visual
  than the plan maps, or no Visual is mapped;
* a Static_Interval of 7 s (Req 29.5), longer than both Max_Static_Interval
  values used (2 s and 6 s);
* a 4 s section card in the silence after the beat (Req 29.6), which fails only
  when the Max_Static_Interval is 2 s;
* a label mismatch (Req 31.11), a Diagram_Spec still invalid after regeneration
  (Req 31.2), or a missing description on a non-demo Visual (Req 31.17).

Tolerated cases are generated too (appearance 0-250 ms after the first word,
demo Visuals without a description). The second property removes or corrupts
one required QA item and expects the gate to fail naming it (Req 32.13).
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.visuals.framecheck import CHECKED_KINDS, FrameCheck
from ddi_ai.visuals.gate import (
    CARD_SPAN,
    DESCRIPTION,
    LABEL_MISMATCH,
    MISSING_FRAME_CHECKS,
    MISSING_PLAN,
    MISSING_TIMELINE,
    ON_SCREEN_TOLERANCE_S,
    SPEC_INVALID,
    STATIC_INTERVAL,
    VISUAL_ON_SCREEN,
    evaluate,
)
from ddi_ai.visuals.labels import format_timestamp

STRIDE_S = 12.0  # beat i starts at STRIDE_S * i
BEAT_S = 8.0  # narration length of every beat
STATIC_FROM_S, STATIC_TO_S = 1.0, 8.0  # 7 s with no change, relative to the beat start
GAP_FROM_S, GAP_TO_S = 3.0, 4.0  # Visual off screen, relative to the beat start
OK_DELAYS = (0.0, 0.1, ON_SCREEN_TOLERANCE_S)
LATE_DELAYS = (0.5, 1.0, 2.0)
EARLY_LEAVES = (0.5, 1.0)
TS = re.compile(r"^\d{2,}:\d{2}\.\d$")

_rare = st.integers(min_value=0, max_value=3).map(lambda k: k == 0)  # ~25 % True


@dataclass(frozen=True)
class BeatCase:
    vtype: str
    mapping: str  # ok | wrong | unmapped | spec_invalid
    delay: float
    early: float  # 0 = leaves at the end of the beat (or later)
    gap: bool
    static: bool
    card: bool
    label: bool
    no_description: bool


@dataclass(frozen=True)
class Lesson:
    beats: tuple[BeatCase, ...]
    max_s: float


@st.composite
def beat_cases(draw: st.DrawFn) -> BeatCase:
    late = draw(_rare)
    return BeatCase(
        vtype=draw(st.sampled_from(("architecture", "flow", "demo"))),
        mapping=draw(st.sampled_from(("ok", "ok", "ok", "ok", "ok", "wrong", "unmapped", "spec_invalid"))),
        delay=draw(st.sampled_from(LATE_DELAYS if late else OK_DELAYS)),
        early=draw(st.sampled_from(EARLY_LEAVES)) if draw(_rare) else 0.0,
        gap=draw(_rare),
        static=draw(_rare),
        card=draw(_rare),
        label=draw(_rare),
        no_description=draw(_rare),
    )


lessons = st.builds(
    Lesson,
    beats=st.lists(beat_cases(), min_size=1, max_size=4).map(tuple),
    max_s=st.sampled_from((2.0, 6.0)),
)


# ---------------------------------------------------------------- building the QA data


def _times(i: int, n: int) -> tuple[float, float, float]:
    """(first word, end of last word, start of the next beat or the end of the Narrated_Span)."""
    s = STRIDE_S * i
    e = s + BEAT_S
    return s, e, (s + STRIDE_S if i < n - 1 else e)


def _card_applies(case: BeatCase, i: int, n: int) -> bool:
    return case.card and i < n - 1  # the card sits in the silence before the next beat


def _pieces(case: BeatCase, i: int, n: int) -> list[tuple[float, float]]:
    """Where the beat's rendered Visual is on screen."""
    s, e, nxt = _times(i, n)
    appear = s + case.delay
    leave = e - case.early if case.early else (e if _card_applies(case, i, n) else nxt)
    if case.gap:
        return [(appear, s + GAP_FROM_S), (s + GAP_TO_S, leave)]
    return [(appear, leave)]


def build(lesson: Lesson) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    cases = lesson.beats
    n = len(cases)
    narrated_end = _times(n - 1, n)[1]
    records, spans, plan_beats, failures, mismatches = [], [], [], [], []
    events: dict[float, tuple[str, str, str]] = {}

    def owner(t: float) -> int:
        return max(i for i in range(n) if _times(i, n)[0] <= t)

    for t in range(int(narrated_end) + 1):
        i = owner(float(t))
        events[float(t)] = ("highlight_move", f"b{i}", f"v{i}")

    for i, case in enumerate(cases):
        bid, vid = f"b{i}", f"v{i}"
        s, e, nxt = _times(i, n)
        pieces = _pieces(case, i, n)
        records.append({
            "beat_id": bid, "narration_start_s": s, "narration_end_s": e, "visual_id": vid,
            "visual_type": case.vtype, "appear_s": pieces[0][0], "leave_s": pieces[-1][1],
            "build_steps_s": [s + 1.0], "timing_source": "word",
        })  # fmt: skip
        kind = "demo" if case.vtype == "demo" else "visual"
        spans += [{"kind": kind, "start": a, "end": b, "visual_id": vid} for a, b in pieces]
        if _card_applies(case, i, n):
            spans.append({"kind": "section_card", "start": e, "end": nxt, "visual_id": None})
        events[s + 1.0] = ("build_step", bid, vid)
        events[s + case.delay] = ("visual_appear", bid, vid)

        visual = None
        if case.mapping in ("ok", "wrong"):
            demo = case.vtype == "demo"
            visual = {
                "visual_id": vid if case.mapping == "ok" else f"x{i}",
                "type": case.vtype,
                "spec": None if demo else f"visual {case.vtype} {vid}",
                "demo_ref": {"segment_id": f"d{i}", "start_s": 0.0, "end_s": BEAT_S} if demo else None,
            }
        description = None if case.vtype == "demo" else ("  " if case.no_description else "A labelled diagram.")
        plan_beats.append({"beat_id": bid, "sentences": [i], "demoable": case.vtype == "demo",
                           "reason": "Explains a part.", "visual": visual, "description": description})  # fmt: skip
        if case.mapping == "spec_invalid":
            failures.append({"beat_id": bid, "reason": "spec_invalid_after_regeneration",
                             "detail": "line 2: unknown element x"})  # fmt: skip
        if case.label:
            mismatches.append({"label": f"Zeta{i}", "visual_id": vid, "beat_id": bid, "timestamp": "00:01.0"})

    for i, case in enumerate(cases):  # 7 s without any change inside the beat
        if case.static:
            s = _times(i, n)[0]
            for t in [t for t in events if s + STATIC_FROM_S < t < s + STATIC_TO_S]:
                del events[t]

    event_rows = [
        {"t": t, "kind": kind, "visual_id": vid, "beat_id": bid, "area": None, "target": None,
         "action": None, "presentation_only": kind == "highlight_move"}
        for t, (kind, bid, vid) in sorted(events.items())
    ]  # fmt: skip
    timeline = {
        "timing_source": "word",
        "max_static_interval_s": lesson.max_s,
        "narrated_span": [0.0, narrated_end],
        "duration_s": narrated_end,
        "beats": records,
        "events": event_rows,
        "spans": spans,
    }
    plan = {"lesson_id": "s01e01", "beats": plan_beats, "failures": failures, "demo_fallbacks": [],
            "label_mismatches": mismatches}  # fmt: skip
    checks = [
        FrameCheck(r["t"], r["kind"], True, r["visual_id"], r["beat_id"], diff=30.0).to_dict()
        for r in event_rows if r["kind"] in CHECKED_KINDS
    ]  # fmt: skip
    return timeline, plan, checks


# ---------------------------------------------------------------- reference model


def _off_screen(case: BeatCase) -> bool:
    return case.delay > ON_SCREEN_TOLERANCE_S or bool(case.early) or case.gap


def expected_failures(lesson: Lesson) -> set[tuple[str, str]]:
    n = len(lesson.beats)
    out: set[tuple[str, str]] = set()
    for i, case in enumerate(lesson.beats):
        bid = f"b{i}"
        s, e, nxt = _times(i, n)
        if case.mapping == "spec_invalid":
            out.add((bid, SPEC_INVALID))
        elif case.mapping in ("unmapped", "wrong") or _off_screen(case):
            out.add((bid, VISUAL_ON_SCREEN))
        if case.static:
            out.add((bid, STATIC_INTERVAL))
        if _card_applies(case, i, n) and nxt - e > lesson.max_s:
            out.add((bid, CARD_SPAN))
        if case.label:
            out.add((bid, LABEL_MISMATCH))
        if case.mapping in ("ok", "wrong") and case.vtype != "demo" and case.no_description:
            out.add((bid, DESCRIPTION))
    return out


def _overlap(a: tuple[float, float], b: tuple[float, float]) -> float:
    return max(0.0, min(a[1], b[1]) - max(a[0], b[0]))


def expected_coverage(lesson: Lesson) -> float:
    """Share of the Narrated_Span with the current beat's mapped Visual on screen, outside long Static_Intervals."""
    n = len(lesson.beats)
    total = _times(n - 1, n)[1]
    bad = [(_times(i, n)[0] + STATIC_FROM_S, _times(i, n)[0] + STATIC_TO_S)
           for i, c in enumerate(lesson.beats) if c.static]  # fmt: skip
    covered = 0.0
    for i, case in enumerate(lesson.beats):
        if case.mapping != "ok":
            continue
        s, _e, nxt = _times(i, n)
        for piece in _pieces(case, i, n):
            shown = (max(piece[0], s), min(piece[1], nxt))
            if shown[1] <= shown[0]:
                continue
            covered += (shown[1] - shown[0]) - sum(_overlap(shown, b) for b in bad)
    return 100.0 * covered / total


# Feature: paid-access-security-and-assistant, Property 28: Visual_Gate evaluation
@settings(max_examples=100, deadline=None)
@given(lesson=lessons)
def test_gate_matches_the_six_conditions(lesson: Lesson) -> None:
    """**Validates: Requirements 32.1, 32.2, 32.3**"""
    timeline, plan, checks = build(lesson)
    r = evaluate("s01e01", timeline, plan, checks)
    expected = expected_failures(lesson)

    assert r.missing == (), r.missing
    # Passes if and only if all six conditions hold.
    assert r.passed == (not expected), [f.message for f in r.failures]
    # The reported failing beats are exactly the violating beats, with the condition each breaks.
    assert {(f.beat_id, f.condition) for f in r.failures} == expected, [f.message for f in r.failures]
    assert set(r.failing_beats) == {bid for bid, _ in expected}
    for f in r.failures:  # Req 32.3: beat id, mm:ss.s span, condition and reason
        assert TS.match(f.start) and TS.match(f.end), f.message
        assert f.reason.strip()
        assert f.to_dict()["beat_id"] == f.beat_id

    # Coverage numbers (Req 32.1).
    n = len(lesson.beats)
    on_screen = sum(1 for c in lesson.beats if c.mapping == "ok" and not _off_screen(c))
    assert (r.beats, r.beats_on_screen) == (n, on_screen)
    assert r.label_mismatches == sum(c.label for c in lesson.beats)
    assert r.coverage_pct is not None
    assert abs(r.coverage_pct - expected_coverage(lesson)) <= 0.1 + 1e-9
    assert r.coverage_pct == round(r.coverage_pct, 1)
    if any(c.static for c in lesson.beats):
        assert r.longest_static_s == STATIC_TO_S - STATIC_FROM_S
    else:
        assert r.longest_static_s is not None and r.longest_static_s <= 1.0


# ---------------------------------------------------------------- missing QA data (Req 32.13)

_DROP = object()


def _removals(timeline: dict[str, Any], plan: dict[str, Any], checks: list[dict[str, Any]]) -> list[tuple]:
    """``(target, path, replacement, names)``: remove (or corrupt) one required item; ``names`` must be reported."""
    out: list[tuple] = [
        ("timeline", (), None, (MISSING_TIMELINE,)),
        ("timeline", (), "{not json", (MISSING_TIMELINE,)),
        ("plan", (), None, (MISSING_PLAN,)),
        ("plan", (), 42, (MISSING_PLAN,)),
        ("checks", (), None, (MISSING_FRAME_CHECKS,)),
    ]
    out += [("timeline", (key,), _DROP, (f"timeline.{key}",))
            for key in ("beats", "narrated_span", "max_static_interval_s", "events", "spans")]  # fmt: skip
    out += [("plan", (key,), _DROP, (f"Visual_Plan.{key}",)) for key in ("beats", "failures", "label_mismatches")]
    for k in range(len(timeline["beats"])):
        label = f"render record #{k + 1} (beat b{k})"
        out += [("timeline", ("beats", k, fld), _DROP, (label, fld))
                for fld in ("narration_start_s", "narration_end_s", "appear_s", "leave_s", "visual_id")]  # fmt: skip
        out.append(("timeline", ("beats", k, "beat_id"), _DROP, (f"render record #{k + 1}: beat_id",)))
        out.append(("plan", ("beats", k, "beat_id"), _DROP, (f"Visual_Plan.beats #{k + 1}: beat_id",)))
    for k, c in enumerate(checks):
        out.append(("checks", (k,), _DROP, (f"frame-diff result for {c['kind']} at {format_timestamp(c['t'])}",)))
    return out


def _apply(data: Any, path: tuple, replacement: Any) -> Any:
    if not path:
        return replacement
    data = copy.deepcopy(data)
    target = data
    for key in path[:-1]:
        target = target[key]
    if replacement is _DROP:
        del target[path[-1]]
    else:
        target[path[-1]] = replacement
    return data


# Feature: paid-access-security-and-assistant, Property 28: Visual_Gate evaluation
@settings(max_examples=100, deadline=None)
@given(lesson=lessons, data=st.data())
def test_removing_a_required_item_fails_and_names_it(lesson: Lesson, data: st.DataObject) -> None:
    """**Validates: Requirements 32.13**"""
    timeline, plan, checks = build(lesson)
    target, path, replacement, names = data.draw(st.sampled_from(_removals(timeline, plan, checks)))
    inputs = {"timeline": timeline, "plan": plan, "checks": checks}
    inputs[target] = _apply(inputs[target], path, replacement)

    r = evaluate("s01e01", inputs["timeline"], inputs["plan"], inputs["checks"])

    assert not r.passed and r.result == "fail"
    assert any(all(name in m for name in names) for m in r.missing), (names, r.missing)
    majors = [f.message for f in r.findings() if f.severity == "major"]
    assert any(all(name in m for name in names) for m in majors), (names, majors)
