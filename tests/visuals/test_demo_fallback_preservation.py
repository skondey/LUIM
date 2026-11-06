"""Preservation tests, spec ``author-voice-and-video-quality-fix``, Property 2 (bugfix.md 3.18).

When one demo command fails, times out or has no usable recording in a lesson whose other
Demoable_Beats have real recorded demos, that one beat keeps mapping to a diagram-family
Visual and gets exactly one ``DemoFallback`` record naming the failure. Nothing is fabricated:
every demo Visual references a recorded, usable segment (parent Req 30.6).

Observed on the unfixed code (read, not run): ``_resolve`` (``ddi_ai/visuals/planner.py``)
matches each demoable beat with ``match_demo``. A usable segment gives a ``demo`` Visual with
``(segment_id, start, start + duration)``. Otherwise the beat is a diagram and a
``DemoFallback(beat_id, command, failure)`` is recorded with ``timeout``,
``outcome_mismatch`` or ``recording_failure``. The broader mapping property is
``tests/visuals/test_demo_mapping_property.py``; this file pins the "one bad beat among real
demos" case that the C6 fix (demo-presence gate) must leave alone.

Offline: pure functions, no LLM, no sandbox.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.visuals.beats import Beat
from ddi_ai.visuals.planner import BeatDraft, RecordedDemo, _resolve
from ddi_ai.visuals.spec.model import VISUAL_TYPES
from ddi_ai.visuals.timeline import DEMO_TYPE

COMMANDS = ("docker ps", "ls -la", "git status", "kubectl get pods")
WORDS = ("Docker", "lists", "every", "running", "container", "for", "you", "now")
BAD_OUTCOMES = {  # generated outcome -> failure type recorded in QA data
    "timeout": "timeout",
    "exit_mismatch": "outcome_mismatch",
    "output_mismatch": "outcome_mismatch",
    "zero_recording": "recording_failure",
    "missing": "recording_failure",  # never recorded at all
}


def segment(segment_id: str, command: str, outcome: str, start_s: float) -> RecordedDemo | None:
    if outcome == "missing":
        return None
    if outcome == "timeout":
        return RecordedDemo(segment_id, command, duration_s=60.0, timed_out=True, start_s=start_s)
    if outcome == "exit_mismatch":
        return RecordedDemo(segment_id, command, exit_status=1, output="error", duration_s=3.0, start_s=start_s)
    if outcome == "output_mismatch":
        return RecordedDemo(segment_id, command, output="error", expected_output="ready", duration_s=3.0,
                            start_s=start_s)  # fmt: skip
    if outcome == "zero_recording":
        return RecordedDemo(segment_id, command, duration_s=0.0, start_s=start_s)
    return RecordedDemo(segment_id, command, output="ready", expected_output="ready", duration_s=2.5,
                        start_s=start_s)  # fmt: skip


@st.composite
def one_bad_beat(draw):
    """2-4 demoable beats with distinct commands; exactly one has no usable recording."""
    n = draw(st.integers(min_value=2, max_value=len(COMMANDS)))
    commands = draw(st.permutations(COMMANDS))[:n]
    bad = draw(st.integers(min_value=0, max_value=n - 1))
    outcome = draw(st.sampled_from(sorted(BAD_OUTCOMES)))
    beats, drafts, demos = [], {}, []
    for i, command in enumerate(commands):
        beat_id = f"s1.b{i + 1}"
        text = " ".join(draw(st.lists(st.sampled_from(WORDS), min_size=4, max_size=6)))
        beats.append(Beat(id=beat_id, section_id="s1", sentences=(i,), text=text))
        seg = segment(f"cast-{i + 1:02d}", f"$ {command}", outcome if i == bad else "success", 5.0 * i)
        if seg is not None:
            demos.append(seg)
        drafts[beat_id] = BeatDraft(
            beat_id=beat_id, demoable=True, reason="The beat narrates a command.", command=command,
            segment_id=draw(st.sampled_from([None, f"cast-{i + 1:02d}"])), visual_id=f"v{i + 1}",
            spec=(
                f"visual {draw(st.sampled_from(('flow', 'architecture', 'layers')))} v{i + 1}\n"
                f'category c1 "containers"\nnode n1 : c1 "containers"\nstep show n1 at {beat_id}:{i % 4}\n'
            ),
        )  # fmt: skip
    order = draw(st.permutations(range(len(demos))))
    return beats, drafts, [demos[k] for k in order], bad, outcome


@settings(max_examples=100, deadline=None)
@given(case=one_bad_beat())
def test_one_failed_step_among_real_demos_falls_back_to_a_diagram_with_a_record(case):
    """**Validates: Requirements 3.18** (Property 2)."""
    beats, drafts, demos, bad, outcome = case
    usable = {d.segment_id: d for d in demos if d.failure is None}

    result = _resolve(beats, drafts, demos, {"fit": False})

    assert len(result.fallbacks) == 1
    fallback = result.fallbacks[0]
    bad_id = beats[bad].id
    assert fallback.beat_id == bad_id
    assert fallback.command == drafts[bad_id].command
    assert fallback.failure == BAD_OUTCOMES[outcome]
    for i, item in enumerate(result.items):
        visual = item.visual
        assert visual is not None, item.problems
        if i == bad:
            assert visual.visual_type != DEMO_TYPE and visual.visual_type in VISUAL_TYPES
            assert visual.demo is None
        else:
            # The other beats keep their real recorded demo: a usable segment, exact recorded span.
            assert visual.visual_type == DEMO_TYPE and visual.demo is not None
            seg_id, start_s, end_s = visual.demo
            assert seg_id in usable
            seg = usable[seg_id]
            assert (start_s, end_s) == (round(seg.start_s, 3), round(seg.start_s + seg.duration_s, 3))
