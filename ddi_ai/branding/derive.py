"""Derived palette (design Part B; Req 7.4, 7.5, 21.10, 29.2).

Every colour the Dashboard_Shell draws is computed here from the seven Theme_Tokens and the
Inspiration_Topic tints, so component and style code reference CSS custom properties only.
``frontend/src/branding/derive.ts`` ports this module with the same order of operations.

Each role is set on ``:root`` as ``--luim-<role>`` plus a ``--luim-<role>-rgb`` triplet
(``"237 207 139"``) so Tailwind alpha modifiers work without colour literals. Idea cards set
``--tint`` and ``--tint-muted`` (and their ``-rgb`` triplets) on the card element.

Fallbacks when the Req 29.2 procedure finds no passing lightness:

- ``label``, ``label_panel``, ``field_border``: ``muted``, as the design table states.
- ``active_text``, ``danger`` and each ``tint_muted``: ``text``. The design states no fallback for
  these roles; ``text`` is used because ``text`` on the surfaces involved is itself checked
  (``text`` on ``panel`` and on every tint are Contrast_Pairs) or, for the active stops, is the
  colour the active label starts from. A failing result is still reported by ``pairs.py``.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, fields

from ddi_ai.branding.contrast import (
    NON_TEXT_MIN,
    TEXT_MIN,
    adjust_to_pass,
    dim,
    hsl_to_rgb,
    luminance,
    min_ratio,
    mix,
    normalise,
    over,
    ratio,
    rgb_triplet,
)
from ddi_ai.branding.fields import THEME_TOKENS

# Formula constants of the Part B table.
PANEL_TO_WEIGHT = 0.33
HOVER_WEIGHT = 0.5
NAV_TEXT_WEIGHT = 0.25
LABEL_DIM_POINTS = 15
ACTIVE_FROM_ALPHA = 0.25
ACTIVE_TEXT_WEIGHT = 0.5
ACTIVE_BORDER_ALPHA = 0.5
TOAST_WEIGHT = 0.5
DANGER_HSL = (0.0, 70.0, 60.0)  # hsl(0deg 70% 60%), then raised to 4.5:1 on panel

# (CSS custom property, DerivedPalette attribute), in the order of the Part B table.
CSS_VARIABLES: tuple[tuple[str, str], ...] = (
    ("--luim-bg", "background"),
    ("--luim-panel", "panel"),
    ("--luim-line", "line"),
    ("--luim-text", "text"),
    ("--luim-muted", "muted"),
    ("--luim-accent", "accent"),
    ("--luim-accent-2", "accent_2"),
    ("--luim-chrome", "chrome"),
    ("--luim-panel-to", "panel_to"),
    ("--luim-hover", "hover"),
    ("--luim-nav-text", "nav_text"),
    ("--luim-label", "label"),
    ("--luim-label-panel", "label_panel"),
    ("--luim-field-border", "field_border"),
    ("--luim-on-accent", "on_accent"),
    ("--luim-active-from", "active_from"),
    ("--luim-active-to", "active_to"),
    ("--luim-active-text", "active_text"),
    ("--luim-active-border", "active_border"),
    ("--luim-progress-track", "progress_track"),
    ("--luim-focus", "focus"),
    ("--luim-toast-bg", "toast_bg"),
    ("--luim-danger", "danger"),
)


@dataclass(frozen=True, slots=True)
class TopicColours:
    """One Inspiration_Topic: its tint and the secondary-line colour drawn on it."""

    tint: str
    tint_muted: str

    def css_variables(self) -> dict[str, str]:
        return {
            "--tint": self.tint,
            "--tint-rgb": rgb_triplet(self.tint),
            "--tint-muted": self.tint_muted,
            "--tint-muted-rgb": rgb_triplet(self.tint_muted),
        }


@dataclass(frozen=True, slots=True)
class DerivedPalette:
    """The seven Theme_Tokens, every derived role of Part B and the topic colours."""

    background: str
    panel: str
    line: str
    text: str
    muted: str
    accent: str
    accent_2: str
    chrome: str
    panel_to: str
    hover: str
    nav_text: str
    label: str
    label_panel: str
    field_border: str
    on_accent: str
    active_from: str
    active_to: str
    active_text: str
    active_border: str
    progress_track: str
    focus: str
    toast_bg: str
    danger: str
    topics: tuple[TopicColours, ...] = ()

    def colour(self, role: str) -> str:
        """The colour of a palette role (an attribute name other than ``topics``)."""
        if role == "topics" or role not in _ROLE_NAMES:
            raise KeyError(role)
        return getattr(self, role)

    def css_variables(self) -> dict[str, str]:
        """``:root`` custom properties: each ``--luim-*`` value followed by its ``-rgb`` triplet."""
        out: dict[str, str] = {}
        for name, role in CSS_VARIABLES:
            value = getattr(self, role)
            out[name] = value
            out[f"{name}-rgb"] = rgb_triplet(value)
        return out

    def topic_css_variables(self) -> list[dict[str, str]]:
        """Per idea card ``--tint``/``--tint-muted`` properties, in topic order."""
        return [topic.css_variables() for topic in self.topics]

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {role: getattr(self, role) for role in _ROLE_NAMES}
        out["topics"] = [{"tint": t.tint, "tint_muted": t.tint_muted} for t in self.topics]
        return out


_ROLE_NAMES: tuple[str, ...] = tuple(f.name for f in fields(DerivedPalette) if f.name != "topics")


def _tints(topics: Sequence[Mapping[str, object] | str]) -> Iterator[str]:
    for i, topic in enumerate(topics):
        tint = topic if isinstance(topic, str) else topic.get("tint") if isinstance(topic, Mapping) else None
        if not isinstance(tint, str):
            raise ValueError(f"inspiration_topics[{i}]: missing tint")
        yield normalise(tint)


def _luminance_between(colour: str, a: str, b: str) -> bool:
    la, lb = luminance(a), luminance(b)
    return min(la, lb) <= luminance(colour) <= max(la, lb)


def derive_palette(
    tokens: Mapping[str, str],
    topics: Sequence[Mapping[str, object] | str] = (),
) -> DerivedPalette:
    """Every derived colour of the Part B table from the seven Theme_Tokens and the topic tints.

    ``tokens`` must hold every Theme_Token as ``#rrggbb`` (either letter case); ``topics`` holds
    Inspiration_Topic items (``{"tint": ...}``) or bare tints. ``ValueError`` names a missing or
    malformed colour.
    """
    t: dict[str, str] = {}
    for name in THEME_TOKENS:
        value = tokens.get(name)
        if not isinstance(value, str):
            raise ValueError(f"missing Theme_Token {name!r}")
        try:
            t[name] = normalise(value)
        except ValueError as exc:
            raise ValueError(f"Theme_Token {name!r}: {exc}") from exc
    bg, panel, line, text, muted, accent, accent_2 = (t[name] for name in THEME_TOKENS)

    # Panel gradient end: keep text on colours between panel and background.
    if any(_luminance_between(c, bg, panel) for c in (text, muted, accent)):
        panel_to = panel
    else:
        panel_to = mix(panel, bg, PANEL_TO_WEIGHT)

    hover = mix(bg, line, HOVER_WEIGHT)
    nav_text = mix(muted, text, NAV_TEXT_WEIGHT)
    label = adjust_to_pass(dim(muted, LABEL_DIM_POINTS, bg), bg, TEXT_MIN) or muted
    label_panel = adjust_to_pass(dim(muted, LABEL_DIM_POINTS, panel), panel, TEXT_MIN) or muted
    field_border = adjust_to_pass(line, panel, NON_TEXT_MIN) or muted

    # Primary-button text: background or text, whichever has the higher minimum ratio
    # against both gradient ends (background on a tie).
    accent_stops = (accent, accent_2)
    on_accent = bg if min_ratio(bg, accent_stops) >= min_ratio(text, accent_stops) else text

    active_from = over(accent_2, ACTIVE_FROM_ALPHA, bg)
    active_to = hover
    active_base = mix(text, accent, ACTIVE_TEXT_WEIGHT)
    worse_stop = active_from if ratio(active_base, active_from) <= ratio(active_base, active_to) else active_to
    active_text = adjust_to_pass(active_base, worse_stop, TEXT_MIN) or text
    active_border = over(accent_2, ACTIVE_BORDER_ALPHA, bg)

    toast_bg = mix(text, accent, TOAST_WEIGHT)
    danger = adjust_to_pass(hsl_to_rgb(*DANGER_HSL), panel, TEXT_MIN) or text

    topic_colours = tuple(
        TopicColours(tint=tint, tint_muted=adjust_to_pass(muted, tint, TEXT_MIN) or text)
        for tint in _tints(topics)
    )

    return DerivedPalette(
        background=bg,
        panel=panel,
        line=line,
        text=text,
        muted=muted,
        accent=accent,
        accent_2=accent_2,
        chrome=bg,
        panel_to=panel_to,
        hover=hover,
        nav_text=nav_text,
        label=label,
        label_panel=label_panel,
        field_border=field_border,
        on_accent=on_accent,
        active_from=active_from,
        active_to=active_to,
        active_text=active_text,
        active_border=active_border,
        progress_track=line,
        focus=accent,
        toast_bg=toast_bg,
        danger=danger,
        topics=topic_colours,
    )


__all__ = ["CSS_VARIABLES", "DerivedPalette", "TopicColours", "derive_palette"]
