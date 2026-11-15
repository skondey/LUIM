"""Contrast_Pairs and the Contrast_Check (design Part B; Req 22.4, 22.5, 22.7).

Each pair names a foreground and a background role of :class:`DerivedPalette`. Derived colours
that are drawn with transparency (the active-item gradient start) are already composited over
their surface by ``derive.py``, so every pair compares two opaque colours. A pair passes only
when its unrounded ratio reaches the required ratio; the reported ratio is rounded down to two
decimal places. ``frontend/src/branding/pairs.ts`` ports this module.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from ddi_ai.branding.contrast import NON_TEXT_MIN, TEXT_MIN, ratio, ratio_2dp
from ddi_ai.branding.derive import DerivedPalette, derive_palette

PairKind = Literal["text", "non-text"]

TOPIC_TINT_PREFIX = "inspiration_topics"


@dataclass(frozen=True, slots=True)
class ContrastPair:
    foreground: str  # DerivedPalette role
    background: str  # DerivedPalette role, or "inspiration_topics[i].tint"
    required: float
    kind: PairKind


def _text(fg: str, bg: str) -> ContrastPair:
    return ContrastPair(fg, bg, TEXT_MIN, "text")


def _non_text(fg: str, bg: str) -> ContrastPair:
    return ContrastPair(fg, bg, NON_TEXT_MIN, "non-text")


# Fixed pairs, in the order of Req 22.4 then 22.5. Topic pairs are added per topic by
# :func:`pairs_for`.
CONTRAST_PAIRS: tuple[ContrastPair, ...] = (
    # Req 22.4: text pairs, 4.5:1.
    _text("text", "background"),
    _text("text", "panel"),
    _text("muted", "background"),
    _text("muted", "panel"),
    _text("accent", "background"),
    _text("accent", "panel"),
    _text("on_accent", "accent"),  # primary-button text on both gradient ends
    _text("on_accent", "accent_2"),
    _text("active_text", "active_from"),  # active navigation text on each gradient stop
    _text("active_text", "active_to"),
    # Req 22.5: non-text pairs, 3:1.
    _non_text("focus", "background"),
    _non_text("focus", "panel"),
    _non_text("field_border", "panel"),
    _non_text("accent_2", "progress_track"),  # progress fill gradient (accent_2 -> accent) on its track
    _non_text("accent", "progress_track"),
)


def topic_role(index: int) -> str:
    return f"{TOPIC_TINT_PREFIX}[{index}].tint"


def pairs_for(palette: DerivedPalette) -> tuple[ContrastPair, ...]:
    """The fixed pairs plus Inspiration_Topic label text (``text``) on each topic tint."""
    return CONTRAST_PAIRS + tuple(_text("text", topic_role(i)) for i in range(len(palette.topics)))


@dataclass(frozen=True, slots=True)
class PairResult:
    foreground: str
    background: str
    foreground_colour: str
    background_colour: str
    required: float
    kind: PairKind
    ratio: float  # unrounded

    @property
    def passes(self) -> bool:
        return self.ratio >= self.required

    @property
    def ratio_2dp(self) -> float:
        return ratio_2dp(self.ratio)

    def to_dict(self) -> dict[str, object]:
        """The ``pairs`` item of the 422 body (Req 22.7)."""
        return {
            "foreground": self.foreground,
            "background": self.background,
            "ratio": self.ratio_2dp,
            "required": self.required,
        }


# Design name for a failing result.
PairFailure = PairResult


def _colour(palette: DerivedPalette, role: str) -> str:
    if role.startswith(f"{TOPIC_TINT_PREFIX}["):
        index = int(role[len(TOPIC_TINT_PREFIX) + 1 : role.index("]")])
        return palette.topics[index].tint
    return palette.colour(role)


def evaluate_pairs(palette: DerivedPalette) -> list[PairResult]:
    """Every Contrast_Pair with its colours and unrounded ratio, in :func:`pairs_for` order."""
    out: list[PairResult] = []
    for pair in pairs_for(palette):
        fg = _colour(palette, pair.foreground)
        bg = _colour(palette, pair.background)
        out.append(PairResult(pair.foreground, pair.background, fg, bg, pair.required, pair.kind, ratio(fg, bg)))
    return out


def check_pairs(palette: DerivedPalette) -> list[PairFailure]:
    """The failing Contrast_Pairs; empty when the palette passes the Contrast_Check."""
    return [result for result in evaluate_pairs(palette) if not result.passes]


def contrast_check(
    tokens: Mapping[str, str], topics: Sequence[Mapping[str, object] | str] = ()
) -> list[PairFailure]:
    """Derive the palette of ``tokens`` and ``topics`` and return its failing pairs."""
    return check_pairs(derive_palette(tokens, topics))


__all__ = [
    "CONTRAST_PAIRS",
    "ContrastPair",
    "PairFailure",
    "PairResult",
    "check_pairs",
    "contrast_check",
    "evaluate_pairs",
    "pairs_for",
    "topic_role",
]
