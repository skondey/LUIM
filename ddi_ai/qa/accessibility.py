"""Accessibility compliance gate (task 24.3; Req 2.9).

Automated WCAG 2.1 AA oriented checks over a course in storage:

* **Captions** (SC 1.2.2): every ``videos/<id>.mp4`` has ``videos/<id>.vtt``;
  cues are ordered and non-overlapping, last 1-7 s, have at most 2 lines of
  at most 42 characters and a reading rate of at most 20 characters/second.
* **Caption accuracy**: WER of the caption text against the narration in
  ``scripts/<id>.json`` (default threshold 0.05).
* **Contrast** (SC 1.4.3): brand theme text/background pairs and the title
  contrast recorded in ``thumbnails/manifest.json`` must be >= 4.5:1.
* **Widgets** (SC 2.1.1, 4.1.2): every widget in ``widgets/<id>.json`` has an
  ARIA label; drag-drop widgets have a keyboard alternative.

These automated checks do not replace manual testing with assistive
technologies (screen readers, keyboard-only and switch navigation) and an
expert accessibility review; passing this gate is necessary, not sufficient.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ddi_ai.brand.kit import BrandKit, contrast_ratio, relative_luminance
from ddi_ai.qa.findings import Finding, GateResult
from ddi_ai.storage.files import FileStorage
from ddi_ai.voice_engine.quality import compute_wer

GATE = "accessibility"
AA_TEXT_CONTRAST = 4.5
DEFAULT_MAX_CAPTION_WER = 0.05
MIN_CUE_SECONDS = 1.0
MAX_CUE_SECONDS = 7.0
MAX_LINE_CHARS = 42
MAX_CUE_LINES = 2
MAX_CHARS_PER_SECOND = 20.0

_TS = r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})"
_TIMING = re.compile(rf"^\s*{_TS}\s+-->\s+{_TS}")
_TAG = re.compile(r"<[^>]+>")


class VTTError(ValueError):
    """The text is not a WebVTT document."""


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    lines: tuple[str, ...]
    identifier: str | None = None

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def plain_lines(self) -> tuple[str, ...]:
        return tuple(_TAG.sub("", line).strip() for line in self.lines)

    @property
    def text(self) -> str:
        return " ".join(line for line in self.plain_lines if line)


def _seconds(h: str | None, m: str, s: str, ms: str) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def parse_vtt(text: str) -> list[Cue]:
    """Parse WebVTT cues (NOTE / STYLE / REGION blocks are skipped)."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", text.strip())
    if not blocks or not blocks[0].startswith("WEBVTT"):
        raise VTTError("missing WEBVTT header")
    cues: list[Cue] = []
    for block in blocks[1:]:
        lines = block.split("\n")
        if lines[0].startswith(("NOTE", "STYLE", "REGION")):
            continue
        identifier = None
        if not _TIMING.match(lines[0]):
            identifier, lines = lines[0].strip(), lines[1:]
        if not lines or not (m := _TIMING.match(lines[0])):
            raise VTTError(f"cue without timing line: {block[:60]!r}")
        g = m.groups()
        cues.append(Cue(start=_seconds(*g[:4]), end=_seconds(*g[4:]), lines=tuple(lines[1:]), identifier=identifier))
    return cues


def _f(severity: str, item: str, message: str) -> Finding:
    return Finding(gate=GATE, severity=severity, item=item, message=message)  # type: ignore[arg-type]


def _duration_excess(seconds: float) -> float:
    """How far a cue duration lies outside the allowed range (for picking the worst cue)."""
    return MIN_CUE_SECONDS - seconds if seconds < MIN_CUE_SECONDS else seconds - MAX_CUE_SECONDS


def check_cues(cues: list[Cue], item: str) -> list[Finding]:
    """Timing and readability rules for one caption track.

    Structural problems (major) are reported per cue. Readability/timing rules
    (minor) are aggregated: at most one finding per rule per track, with the
    number of offending cues and the worst example.
    """
    if not cues:
        return [_f("blocker", item, "caption track has no cues")]
    out: list[Finding] = []
    # rule -> list of (cue number, measured value)
    durations: list[tuple[int, float]] = []
    line_counts: list[tuple[int, int]] = []
    line_lengths: list[tuple[int, int]] = []
    rates: list[tuple[int, float]] = []
    prev: Cue | None = None
    for i, cue in enumerate(cues, start=1):
        where = f"{item}#{i}"
        if cue.end <= cue.start:
            out.append(_f("major", where, "cue ends before it starts"))
        if prev is not None:
            if cue.start < prev.start:
                out.append(_f("major", where, "cues are out of order"))
            elif cue.start < prev.end:
                out.append(_f("major", where, f"cue overlaps the previous cue by {prev.end - cue.start:.2f}s"))
        prev = cue
        if cue.end > cue.start and not MIN_CUE_SECONDS <= cue.duration <= MAX_CUE_SECONDS:
            durations.append((i, cue.duration))
        lines = [line for line in cue.plain_lines if line]
        if not lines:
            out.append(_f("major", where, "cue has no text"))
            continue
        if len(lines) > MAX_CUE_LINES:
            line_counts.append((i, len(lines)))
        if (longest := max(len(line) for line in lines)) > MAX_LINE_CHARS:
            line_lengths.append((i, longest))
        if cue.duration > 0 and (cps := len(cue.text) / cue.duration) > MAX_CHARS_PER_SECOND:
            rates.append((i, cps))

    name = item.rsplit("/", 1)[-1]
    total = len(cues)
    if rates:
        n, v = max(rates, key=lambda x: x[1])
        out.append(_f("minor", item, f"{name}: {len(rates)} of {total} cues exceed {MAX_CHARS_PER_SECOND} chars/s "
                                     f"(worst {v:.1f} at cue #{n})"))
    if durations:
        n, v = max(durations, key=lambda x: _duration_excess(x[1]))
        out.append(_f("minor", item, f"{name}: {len(durations)} of {total} cues outside "
                                     f"{MIN_CUE_SECONDS}-{MAX_CUE_SECONDS}s (worst {v:.2f}s at cue #{n})"))
    if line_counts:
        n, v = max(line_counts, key=lambda x: x[1])
        out.append(_f("minor", item, f"{name}: {len(line_counts)} of {total} cues have more than {MAX_CUE_LINES} lines "
                                     f"(worst {v} lines at cue #{n})"))
    if line_lengths:
        n, v = max(line_lengths, key=lambda x: x[1])
        out.append(_f("minor", item, f"{name}: {len(line_lengths)} of {total} cues have lines over {MAX_LINE_CHARS} "
                                     f"characters (worst {v} characters at cue #{n})"))
    return out


def narration_text(script: dict[str, Any]) -> str:
    """Concatenated narration of a ``scripts/<id>.json`` document."""
    return " ".join(str(s.get("narration") or "") for s in script.get("sections") or [] if isinstance(s, dict)).strip()


def check_captions(storage: FileStorage, slug: str, *, max_wer: float = DEFAULT_MAX_CAPTION_WER) -> list[Finding]:
    root = f"courses/{slug}"
    out: list[Finding] = []
    for video in storage.list(f"{root}/videos"):
        if not video.endswith(".mp4"):
            continue
        stem = video[: -len(".mp4")]
        lesson_id = stem.rsplit("/", 1)[-1]
        vtt_key = f"{stem}.vtt"
        if not storage.exists(vtt_key):
            out.append(_f("blocker", lesson_id, f"video {video} has no captions ({vtt_key})"))
            continue
        try:
            cues = parse_vtt(storage.read_bytes(vtt_key).decode("utf-8"))
        except (VTTError, UnicodeDecodeError) as exc:
            out.append(_f("blocker", vtt_key, f"invalid WebVTT: {exc}"))
            continue
        out.extend(check_cues(cues, vtt_key))
        script_key = f"{root}/scripts/{lesson_id}.json"
        if cues and storage.exists(script_key):
            try:
                reference = narration_text(json.loads(storage.read_bytes(script_key)))
            except ValueError as exc:
                out.append(_f("major", script_key, f"unreadable script JSON: {exc}"))
                continue
            if reference:
                result = compute_wer(reference, " ".join(c.text for c in cues))
                if result.wer > max_wer:
                    out.append(_f("major", vtt_key, f"caption WER {result.wer:.3f} vs narration exceeds {max_wer:.3f}"))
    return out


def check_color_pairs(pairs: Iterable[tuple[str, str, str]], *, minimum: float = AA_TEXT_CONTRAST) -> list[Finding]:
    """``pairs`` = (name, foreground hex, background hex)."""
    out = []
    for name, fg, bg in pairs:
        ratio = contrast_ratio(fg, bg)
        if ratio < minimum:
            out.append(_f("major", name, f"contrast {ratio:.2f}:1 of {fg} on {bg} is below {minimum}:1"))
    return out


def theme_pairs(kit: BrandKit) -> list[tuple[str, str, str]]:
    """Body-text pairs used on slides for every subject theme."""
    pairs = []
    for key, theme in kit.subject_themes.items():
        pairs.append((f"theme:{key}:dark", kit.colors.text_on_dark, theme.background_dark))
        pairs.append((f"theme:{key}:light", kit.colors.text, theme.background_light))
    return pairs


def check_thumbnail_manifest(storage: FileStorage, slug: str, *, minimum: float = AA_TEXT_CONTRAST) -> list[Finding]:
    key = f"courses/{slug}/thumbnails/manifest.json"
    if not storage.exists(key):
        return []
    try:
        items = json.loads(storage.read_bytes(key)).get("items") or []
    except (ValueError, AttributeError) as exc:
        return [_f("major", key, f"unreadable thumbnail manifest: {exc}")]
    out = []
    for item in items:
        tid = str(item.get("id", "?"))
        for fmt, ratio in (item.get("contrast") or {}).items():
            if float(ratio) < minimum:
                out.append(_f("major", f"thumbnail:{tid}:{fmt}", f"title contrast {float(ratio):.2f}:1 is below {minimum}:1"))
        if not str(item.get("alt_text") or "").strip():
            out.append(_f("major", f"thumbnail:{tid}", "thumbnail has no alt text"))
    return out


def check_widgets(storage: FileStorage, slug: str) -> list[Finding]:
    out = []
    for key in storage.list(f"courses/{slug}/widgets"):
        if not key.endswith(".json"):
            continue
        try:
            widgets = json.loads(storage.read_bytes(key)).get("widgets") or []
        except (ValueError, AttributeError) as exc:
            out.append(_f("major", key, f"unreadable widgets JSON: {exc}"))
            continue
        for w in widgets:
            wid = f"{key}:{w.get('id', '?')}"
            a11y = w.get("accessibility") or {}
            if not str(a11y.get("aria_label") or "").strip():
                out.append(_f("major", wid, "widget has no aria_label"))
            if w.get("type") == "drag_drop" and not str(a11y.get("keyboard_alternative") or "").strip():
                out.append(_f("blocker", wid, "drag_drop widget has no keyboard alternative"))
            if w.get("type") in {"scenario_chat", "terminal_emulator"} and not a11y.get("live_region"):
                out.append(_f("minor", wid, "dynamic output is not announced (live_region off)"))
    return out


def check_accessibility(
    storage: FileStorage, slug: str, *, max_wer: float = DEFAULT_MAX_CAPTION_WER, brand_kit: BrandKit | None = None
) -> GateResult:
    findings = check_captions(storage, slug, max_wer=max_wer)
    if brand_kit is not None:
        findings += check_color_pairs(theme_pairs(brand_kit))
    findings += check_thumbnail_manifest(storage, slug)
    findings += check_widgets(storage, slug)
    return GateResult.from_findings(GATE, findings)


__all__ = [
    "AA_TEXT_CONTRAST",
    "Cue",
    "GATE",
    "VTTError",
    "check_accessibility",
    "check_captions",
    "check_color_pairs",
    "check_cues",
    "check_thumbnail_manifest",
    "check_widgets",
    "contrast_ratio",
    "narration_text",
    "parse_vtt",
    "relative_luminance",
    "theme_pairs",
]
