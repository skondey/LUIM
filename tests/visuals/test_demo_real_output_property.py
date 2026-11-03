# Feature: paid-access-security-and-assistant, Property 17: Demo-only real output
"""Property 17: Demo-only real output (task 18.2).

*For any* recorded cast and any overlay settings (zoom, crop, pan, callouts),
every text line visible in rendered demo frames is a line or a contiguous slice
of a line present in the recorded cast.

Casts have the shape :class:`~ddi_ai.demo.executor.DemoExecutor` writes
(prompt, one event per typed character, Enter, the real output, the next
prompt). Overlay settings vary the zoom (minimum font, layout, terminal width,
hence re-wrapping), the crop (visible rows and columns), the pan (frame window
and freeze, which drive the scroll position) and the callout band (the current
command highlight and the side panel). The configured prompt stands for the
recorded ``"$ "``.

**Validates: Requirements 30.5**
"""

from __future__ import annotations

import functools
import json

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.brand.kit import load_brand_kit
from ddi_ai.video_pipeline.demo_render import (
    CAST_PROMPT,
    DEFAULT_PROMPT,
    DemoClipOptions,
    DemoPacing,
    frame_plan,
    panel_for,
    prepare_clip,
    terminal_lines,
    unrecorded_lines,
)
from ddi_ai.video_pipeline.slides import SlideStyle

WORDS = ("ls", "-la", "echo", "hello", "cat", "notes.txt", "docker", "ps", "git", "status", "kubectl", "get", "pods")
# Output text: no "$", "#" or "@", so an output line can never look like a drawn prompt.
OUTPUT_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 .-_/:=,()[]"
PROMPTS = (DEFAULT_PROMPT, CAST_PROMPT, "dev@box:~/app$ ", "root@host:/srv# ")


@functools.cache
def _style() -> SlideStyle:
    return SlideStyle.from_kit(load_brand_kit(), domain="software")


def _norm(text: str) -> str:
    return " ".join(text.split())


@st.composite
def sessions(draw):
    """(cast text, recorded lines as the viewer reads them) for 1-3 commands."""
    width = draw(st.integers(40, 160))
    commands = draw(st.lists(st.lists(st.sampled_from(WORDS), min_size=1, max_size=4).map(" ".join),
                             min_size=1, max_size=3))  # fmt: skip
    events: list[list] = []
    t = 0.0

    def add(data: str) -> None:
        nonlocal t
        events.append([round(t, 3), "o", data])
        t += 0.05

    recorded: list[str] = []
    add(CAST_PROMPT)
    for command in commands:
        for ch in command:
            add(ch)
        add("\r\n")
        recorded.append(_norm(CAST_PROMPT + command))
        lines = draw(st.lists(st.text(alphabet=OUTPUT_ALPHABET, max_size=120), max_size=4))
        if lines:
            shown = list(lines)
            if draw(st.booleans()):  # coloured output (ANSI is cell colour, not text)
                shown[0] = f"\x1b[34m{shown[0]}\x1b[0m"
            add("\r\n".join(shown) + "\r\n")
            recorded.extend(_norm(line) for line in lines)
        add(CAST_PROMPT)
    header = json.dumps({"version": 2, "width": width, "height": 30, "timestamp": 0})
    cast = "\n".join([header, *map(json.dumps, events)])
    return cast, [r for r in recorded if r]


overlays = st.fixed_dictionaries(
    {
        "layout": st.sampled_from(("split", "full")),
        "min_font": st.integers(20, 40),
        "scale": st.floats(0.5, 1.5),
        "prompt": st.sampled_from(PROMPTS),
        "start": st.integers(0, 90),
        "frames": st.integers(1, 240),
        "freeze": st.integers(0, 60),
        "bullets": st.lists(st.text(alphabet=OUTPUT_ALPHABET, min_size=1, max_size=40), max_size=3),
    }
)


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(session=sessions(), overlay=overlays)
def test_rendered_demo_frames_show_only_recorded_text(session, overlay):
    cast, recorded = session
    panel = panel_for("Keyword", overlay["bullets"], entry_frames=overlay["frames"] + overlay["freeze"],
                      offset_frames=0)  # fmt: skip
    options = DemoClipOptions(pacing=DemoPacing(), scale=overlay["scale"], layout=overlay["layout"],
                              min_font=overlay["min_font"], prompt=overlay["prompt"], title="bash — Demo",
                              tool="bash", panel=panel)  # fmt: skip
    clip = prepare_clip(cast, _style(), options)
    plan = frame_plan(clip.states, clip.layout, start_frame=overlay["start"], frames=overlay["frames"],
                      freeze_frames=overlay["freeze"], panel=panel)  # fmt: skip
    keys = list(dict.fromkeys(k for k, _ in plan))

    # The module's own check, on the frames shown and on every emulator state.
    assert unrecorded_lines(clip, cast, keys) == []
    assert unrecorded_lines(clip, cast) == []

    # Independent check against the lines this test recorded.
    drawn_prompt = (overlay["prompt"] if clip.retimed.paced else CAST_PROMPT).rstrip()
    for key in keys:
        for raw in terminal_lines(clip, key):
            line = raw.rstrip()
            if line.startswith(drawn_prompt):
                line = CAST_PROMPT.rstrip() + line[len(drawn_prompt):]
            line = _norm(line)
            if line:
                assert any(line in rec for rec in recorded), f"{raw!r} is not recorded output"
