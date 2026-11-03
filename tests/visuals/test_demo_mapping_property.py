# Feature: paid-access-security-and-assistant, Property 16: Demo mapping never fabricates
"""Property 16: Demo mapping never fabricates (task 18.6).

*For any* set of beats with demoable classification and any inventory of
recorded segments with random outcomes (success, outcome mismatch, timeout,
missing or zero recording):

- a demoable beat with a successful matching segment maps to that segment
- every other beat maps to a diagram-family Visual type
- each failed demo is recorded with its failure type
- no Visual references a segment that was not recorded in the run

**Validates: Requirements 30.3, 30.4, 30.6, 30.7**
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.visuals.beats import Beat
from ddi_ai.visuals.planner import BeatDraft, RecordedDemo, _resolve
from ddi_ai.visuals.spec.model import VISUAL_TYPES
from ddi_ai.visuals.timeline import DEMO_TYPE

#: Commands that may be recorded; "helm list" is narrated but never recorded (missing recording).
RECORDABLE = ("docker ps", "ls -la", "git status", "kubectl get pods")
NARRATED = (*RECORDABLE, "helm list")
OUTCOMES = ("success", "exit_mismatch", "output_mismatch", "timeout", "zero_recording")
#: Failure type each generated outcome must be reported as (None: usable).
FAILURE_OF = {
    "success": None,
    "exit_mismatch": "outcome_mismatch",
    "output_mismatch": "outcome_mismatch",
    "timeout": "timeout",
    "zero_recording": "recording_failure",
}
WORDS = ("Docker", "lists", "every", "running", "container", "for", "you", "now")


def recorded_form(command: str, variant: int) -> str:
    """How the sandbox wrote the command line (same normalised tokens)."""
    return (command, f"$ {command}", command.upper(), f"`{command}`")[variant]


def narrated_form(command: str, variant: int) -> str:
    return (command, f"  {command} ", command.replace(" ", "  "))[variant]


def make_segment(segment_id: str, command: str, outcome: str, start_s: float) -> RecordedDemo:
    if outcome == "exit_mismatch":
        return RecordedDemo(segment_id, command, exit_status=1, output="error", duration_s=3.0, start_s=start_s)
    if outcome == "output_mismatch":
        return RecordedDemo(segment_id, command, output="error", expected_output="ready", duration_s=3.0,
                            start_s=start_s)  # fmt: skip
    if outcome == "timeout":
        return RecordedDemo(segment_id, command, duration_s=60.0, timed_out=True, start_s=start_s)
    if outcome == "zero_recording":
        return RecordedDemo(segment_id, command, duration_s=0.0, start_s=start_s)
    return RecordedDemo(segment_id, command, output="ready", expected_output="ready", duration_s=2.5,
                        start_s=start_s)  # fmt: skip


@st.composite
def runs(draw):
    # Inventory: per recordable command, 0-2 segments with random outcomes (0: missing recording).
    inventory: list[tuple[RecordedDemo, str, str]] = []  # (segment, command it performs, outcome)
    start = 0.0
    for command in RECORDABLE:
        for outcome in draw(st.lists(st.sampled_from(OUTCOMES), max_size=2)):
            seg = make_segment(f"cast-{len(inventory) + 1:02d}",
                               recorded_form(command, draw(st.integers(0, 3))), outcome, start)  # fmt: skip
            inventory.append((seg, command, outcome))
            start += 5.0
    order = draw(st.permutations(range(len(inventory))))
    inventory = [inventory[k] for k in order]
    recorded_ids = [seg.segment_id for seg, _, _ in inventory]

    n = draw(st.integers(1, 6))
    beats, drafts, narrated = [], {}, {}
    for i in range(n):
        beat_id = f"s1.b{i + 1}"
        text = " ".join(draw(st.lists(st.sampled_from(WORDS), min_size=4, max_size=6)))
        beats.append(Beat(id=beat_id, section_id="s1", sentences=(i,), text=text))
        command = draw(st.sampled_from(NARRATED))
        narrated[beat_id] = command
        drafts[beat_id] = BeatDraft(
            beat_id=beat_id,
            demoable=draw(st.booleans()),
            reason="The beat narrates a command.",
            command=narrated_form(command, draw(st.integers(0, 2))),
            # The LLM may prefer any recorded segment, none, or one that was never recorded.
            segment_id=draw(st.sampled_from([None, "cast-99", *recorded_ids])),
            visual_id=f"v{i + 1}",
            spec=(
                f"visual {draw(st.sampled_from(('flow', 'architecture', 'layers')))} v{i + 1}\n"
                f'category c1 "containers"\nnode n1 : c1 "containers"\nstep show n1 at {beat_id}:{i % 4}\n'
            ),
        )
    return beats, drafts, narrated, inventory


@settings(max_examples=100, deadline=None)
@given(run=runs())
def test_demo_mapping_never_fabricates(run):
    beats, drafts, narrated, inventory = run
    demos = [seg for seg, _, _ in inventory]
    by_id = {seg.segment_id: seg for seg in demos}
    result = _resolve(beats, drafts, demos, {"fit": False})
    fallbacks = {f.beat_id: f for f in result.fallbacks}
    assert len(fallbacks) == len(result.fallbacks)  # at most one record per beat

    for item in result.items:
        beat_id = item.beat.id
        draft = drafts[beat_id]
        candidates = [(seg, outcome) for seg, command, outcome in inventory if command == narrated[beat_id]]
        usable = {seg.segment_id for seg, outcome in candidates if FAILURE_OF[outcome] is None}
        visual = item.visual
        assert visual is not None, item.problems

        if visual.visual_type == DEMO_TYPE:
            # Never a segment that was not recorded, and only a successful one for this command.
            assert draft.demoable and visual.demo is not None
            seg_id, start_s, end_s = visual.demo
            assert seg_id in by_id and seg_id in usable
            seg = by_id[seg_id]
            assert (start_s, end_s) == (round(seg.start_s, 3), round(seg.start_s + seg.duration_s, 3))
            assert beat_id not in fallbacks
            continue

        assert visual.visual_type in VISUAL_TYPES and visual.demo is None
        if draft.demoable:
            assert not usable, f"beat {beat_id} has a usable segment but fell back"
            fb = fallbacks[beat_id]
            assert fb.command == " ".join(draft.command.split())
            expected = {FAILURE_OF[o] for _, o in candidates} if candidates else {"recording_failure"}
            assert fb.failure in expected
        else:
            assert beat_id not in fallbacks
