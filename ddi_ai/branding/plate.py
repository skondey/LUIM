"""Logo plate rule (design Part C; Req 26.8, 27.6).

```text
logo_plate(rep, surface, candidates) =
    None                                     if ratio(rep, surface) >= 3.0
    first c in candidates with ratio(c, rep) >= 3.0, else the better of #ffffff and #000000
candidates = [text, background, #ffffff, #000000]   (Theme_Tokens of the branding in use)
```

``rep`` is the Logo's representative colour (``logo_colors.blue`` of the Default Logo, or the
stored ``rep_color`` of an uploaded Logo). ``frontend/src/branding/plate.ts`` ports this module
with the same order of operations, and both are checked against the shared vectors. Ratios are
the unrounded values of :mod:`ddi_ai.branding.contrast`. "Better" means the higher ratio against
``rep``; on a tie white is chosen.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from ddi_ai.branding.contrast import NON_TEXT_MIN, ColourLike, normalise, ratio

WHITE = "#ffffff"
BLACK = "#000000"
PLATE_MIN = NON_TEXT_MIN  # 3:1, the WCAG non-text minimum


def plate_candidates(tokens: Mapping[str, str]) -> list[str]:
    """``[text, background, #ffffff, #000000]`` from the Theme_Tokens of the branding in use."""
    return [normalise(tokens["text"]), normalise(tokens["background"]), WHITE, BLACK]


def logo_plate(rep: ColourLike, surface: ColourLike, candidates: Iterable[ColourLike]) -> str | None:
    """The plate colour to put behind the Logo on ``surface``, or ``None`` when none is needed."""
    if ratio(rep, surface) >= PLATE_MIN:
        return None
    for colour in candidates:
        if ratio(colour, rep) >= PLATE_MIN:
            return normalise(colour)
    return WHITE if ratio(WHITE, rep) >= ratio(BLACK, rep) else BLACK


def logo_plate_for(rep: ColourLike, surface: ColourLike, tokens: Mapping[str, str]) -> str | None:
    """:func:`logo_plate` with the candidates built from ``tokens``."""
    return logo_plate(rep, surface, plate_candidates(tokens))


__all__ = ["BLACK", "PLATE_MIN", "WHITE", "logo_plate", "logo_plate_for", "plate_candidates"]
