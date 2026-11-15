#!/usr/bin/env python3
"""Generate the shared contrast data (design Part B; Req 22.8, 22.9, 29.2).

Writes two files that the Python and TypeScript contrast modules are tested against:

* ``config/branding/srgb_linear.json``: the 256 sRGB-to-linear values, 17 significant digits
  each, computed with ``ddi_ai.branding.contrast.srgb_to_linear``. A 17-digit decimal converts
  back to the exact double it was printed from, so both languages read identical values.
* ``tests/fixtures/branding/contrast_vectors.json``: colour pairs with unrounded and rounded
  ratios, ``adjust_to_pass``, ``dim``, ``mix`` and HSL cases, the reference colours of design
  Table B, the derived palettes and Contrast_Pair results of the Default_Branding and a
  test Org_Branding, and ``logo_plate`` cases (design Part C, Property 56: ``rep``, ``surface``,
  ``candidates`` and the ``result`` of ``ddi_ai.branding.plate.logo_plate``, ``null`` for no
  plate). Inputs are fixed or drawn from a seeded generator, so the output is the same on every
  run.

``--check`` regenerates both files in memory and exits 1 when a committed file is missing or
differs (line endings are ignored). Exit 2 when ``config/branding/default.json`` cannot be read.

Usage: ``python scripts/gen_contrast_vectors.py [--check] [--root REPO_ROOT]``
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

DEFAULT_ROOT = Path(__file__).resolve().parents[1]
SRGB_RELPATH = Path("config") / "branding" / "srgb_linear.json"
VECTORS_RELPATH = Path("tests") / "fixtures" / "branding" / "contrast_vectors.json"
DEFAULT_BRANDING_RELPATH = Path("config") / "branding" / "default.json"

SEED = 20270115
RANDOM_PAIRS = 200
RANDOM_ADJUST = 100
RANDOM_DIM = 30
RANDOM_MIX = 50
RANDOM_HSL = 50
RANDOM_PLATE = 100
MINIMUMS = (3.0, 4.5, 7.0)
MIX_WEIGHTS = (0.25, 0.33, 0.5)

THEME_TOKENS = ("background", "panel", "line", "text", "muted", "accent", "accent_2")

# Test Org_Branding: a light theme in which all seven Theme_Tokens differ from Default_Branding,
# so the vectors cover the "lightness down" branch of the Req 29.2 procedure. Every colour comes
# from the existing Brand_Kit (discovery/brand_kit.json).
TEST_ORG_TOKENS: dict[str, str] = {
    "background": "#f4f7fc",  # colors.background
    "panel": "#ffffff",  # colors.text_on_dark
    "line": "#eef6fb",  # technology.background_light
    "text": "#0f172a",  # colors.text
    "muted": "#0423ba",  # logo_colors.blue
    "accent": "#081a45",  # colors.primary
    "accent_2": "#0369a1",  # business.accent_2
}
TEST_ORG_TINTS: tuple[str, ...] = ("#eef6fb", "#f5f3ff", "#effaf6", "#faf6f0")

# Design Table B: (reference colour, surface, required ratio).
TABLE_B: tuple[tuple[str, str, float], ...] = (
    ("#687387", "#090d14", 4.5),  # nav label
    ("#6c7585", "#090d14", 4.5),  # footer
    ("#6c7585", "#070a10", 4.5),
    ("#776a50", "#070a10", 4.5),  # quote attribution
    ("#3a4355", "#10151f", 3.0),  # input border on panel
    ("#252b37", "#10151f", 3.0),  # select border on panel
)

FIXED_PAIRS: tuple[tuple[str, str], ...] = (
    ("#000000", "#ffffff"),
    ("#ffffff", "#000000"),
    ("#777777", "#777777"),
    ("#ffffff", "#ffffff"),
    ("#000000", "#000000"),
    ("#ff0000", "#00ff00"),
    ("#0000ff", "#ffff00"),
)

FIXED_ADJUST: tuple[tuple[str, str, float], ...] = (
    ("#f6f3ed", "#070a10", 4.5),  # already passes: returned unchanged
    ("#777777", "#777777", 7.0),  # no lightness reaches 7:1: None
    ("#000000", "#000000", 4.5),  # black on black: lightens
    ("#ffffff", "#ffffff", 4.5),  # equal luminance moves up, clamps at 100 at once: None
)

# Logo plate rule (design Part C): (rep, surface, candidates). Covers all three branches.
_DEFAULT_PLATE_CANDIDATES = ("#f6f3ed", "#070a10", "#ffffff", "#000000")
FIXED_PLATE: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("#edcf8b", "#070a10", _DEFAULT_PLATE_CANDIDATES),  # rep reaches 3:1 on the surface: no plate
    ("#081a45", "#070a10", _DEFAULT_PLATE_CANDIDATES),  # dark Logo on dark: the light text token
    ("#081a45", "#070a10", ("#ffffff", "#f6f3ed")),  # both pass: the earlier candidate wins
    ("#777777", "#777777", ("#777777",)),  # no candidate passes: black (4.69) beats white (4.48)
    ("#3a3a3a", "#3a3a3a", ()),  # no candidates: white
)

FIXED_HSL: tuple[str, ...] = (
    "#000000", "#ffffff", "#808080", "#ff0000", "#00ff00", "#0000ff",
    "#ffff00", "#00ffff", "#ff00ff", "#9099ab", "#edcf8b", "#b88b44",
)


def _colour(rng: random.Random) -> str:
    return f"#{rng.getrandbits(24):06x}"


def _pick(rng: random.Random, options: Sequence[Any]) -> Any:
    return options[rng.getrandbits(8) % len(options)]


def srgb_text(table: Sequence[float]) -> str:
    """The table file: one 17-significant-digit value per line."""
    return "[\n" + ",\n".join(f"  {format(v, '.17g')}" for v in table) + "\n]\n"


def _palette_entry(tokens: dict[str, str], tints: Sequence[str]) -> dict[str, Any]:
    from ddi_ai.branding.derive import derive_palette
    from ddi_ai.branding.pairs import evaluate_pairs

    palette = derive_palette(tokens, list(tints))
    return {
        "tokens": dict(tokens),
        "topics": list(tints),
        "palette": palette.to_dict(),
        "css_variables": palette.css_variables(),
        "topic_css_variables": palette.topic_css_variables(),
        "pairs": [
            {
                "foreground": r.foreground,
                "background": r.background,
                "foreground_colour": r.foreground_colour,
                "background_colour": r.background_colour,
                "required": r.required,
                "kind": r.kind,
                "ratio": r.ratio,
                "ratio_2dp": r.ratio_2dp,
                "passes": r.passes,
            }
            for r in evaluate_pairs(palette)
        ],
    }


def build_vectors(default_fields: dict[str, Any]) -> dict[str, Any]:
    """The vectors file content, computed with the contrast module's current table."""
    from ddi_ai.branding import contrast as c
    from ddi_ai.branding import plate as p

    rng = random.Random(SEED)

    def pair(a: str, b: str) -> dict[str, Any]:
        r = c.ratio(a, b)
        return {"a": a, "b": b, "luminance_a": c.luminance(a), "luminance_b": c.luminance(b),
                "ratio": r, "ratio_2dp": c.ratio_2dp(r)}

    def adjust(fg: str, bg: str, minimum: float) -> dict[str, Any]:
        return {"fg": fg, "bg": bg, "minimum": minimum, "result": c.adjust_to_pass(fg, bg, minimum)}

    default_tokens = {name: default_fields[name] for name in THEME_TOKENS}
    default_tints = [topic["tint"] for topic in default_fields.get("inspiration_topics", [])]

    pairs = [pair(a, b) for a, b in FIXED_PAIRS]
    pairs += [pair(default_tokens[fg], default_tokens[bg])
              for fg in ("text", "muted", "accent") for bg in ("background", "panel")]
    pairs += [pair(fg, bg) for fg, bg, _ in TABLE_B]
    pairs += [pair(_colour(rng), _colour(rng)) for _ in range(RANDOM_PAIRS)]

    adjust_cases = [adjust(fg, bg, m) for fg, bg, m in TABLE_B + FIXED_ADJUST]
    adjust_cases += [adjust(_colour(rng), _colour(rng), _pick(rng, MINIMUMS)) for _ in range(RANDOM_ADJUST)]

    dim_cases = []
    for _ in range(RANDOM_DIM):
        colour, surface = _colour(rng), _colour(rng)
        dim_cases.append({"colour": colour, "points": 15, "surface": surface,
                          "result": c.dim(colour, 15, surface)})

    mix_cases = []
    for _ in range(RANDOM_MIX):
        a, b, t = _colour(rng), _colour(rng), _pick(rng, MIX_WEIGHTS)
        mix_cases.append({"a": a, "b": b, "t": t, "mix": c.mix(a, b, t), "over": c.over(a, t, b)})

    hsl_cases = []
    for colour in [*FIXED_HSL, *(_colour(rng) for _ in range(RANDOM_HSL))]:
        h, s, lt = c.rgb_to_hsl(colour)
        hsl_cases.append({"colour": colour, "hsl": [h, s, lt], "round_trip": c.hsl_to_rgb(h, s, lt)})

    table_b = []
    for reference, surface, required in TABLE_B:
        adjusted = c.adjust_to_pass(reference, surface, required)
        table_b.append({
            "reference": reference,
            "surface": surface,
            "required": required,
            "ratio_before": c.ratio_2dp(c.ratio(reference, surface)),
            "adjusted": adjusted,
            "ratio_after": None if adjusted is None else c.ratio_2dp(c.ratio(adjusted, surface)),
        })

    # Drawn after every other random case, so adding them left the earlier values unchanged.
    def plate_case(rep: str, surface: str, candidates: Sequence[str]) -> dict[str, Any]:
        return {"rep": rep, "surface": surface, "candidates": list(candidates),
                "result": p.logo_plate(rep, surface, candidates)}

    plate_cases = [plate_case(rep, surface, cands) for rep, surface, cands in FIXED_PLATE]
    plate_token_sets = (default_tokens, TEST_ORG_TOKENS)
    for _ in range(RANDOM_PLATE):
        rep = _colour(rng)
        branch = rng.getrandbits(8) % 3
        if branch < len(plate_token_sets):
            # The candidates of a real branding, on one of its own surfaces.
            tokens = plate_token_sets[branch]
            surface = c.normalise(tokens[_pick(rng, ("background", "panel"))])
            candidates = p.plate_candidates(tokens)
        else:
            surface = _colour(rng)
            candidates = [_colour(rng) for _ in range(rng.getrandbits(8) % 5)]
        plate_cases.append(plate_case(rep, surface, candidates))

    return {
        "schema_version": 1,
        "generator": "scripts/gen_contrast_vectors.py",
        "seed": SEED,
        "pairs": pairs,
        "adjust_to_pass": adjust_cases,
        "dim": dim_cases,
        "mix": mix_cases,
        "hsl": hsl_cases,
        "table_b": table_b,
        "logo_plate": plate_cases,
        "palettes": {
            "default": _palette_entry(default_tokens, default_tints),
            "test_org": _palette_entry(TEST_ORG_TOKENS, TEST_ORG_TINTS),
        },
    }


def vectors_text(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _same(path: Path, text: str) -> bool:
    try:
        current = path.read_text(encoding="utf-8")
    except OSError:
        return False
    return current.replace("\r\n", "\n") == text


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 when a committed file differs")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT,
                        help="repository root (default: %(default)s)")
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    from ddi_ai.branding import contrast

    default_path = root / DEFAULT_BRANDING_RELPATH
    try:
        default_fields = json.loads(default_path.read_text(encoding="utf-8"))["fields"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"{DEFAULT_BRANDING_RELPATH.as_posix()}: cannot be read ({exc.__class__.__name__})")
        return 2

    srgb_path = root / SRGB_RELPATH
    vectors_path = root / VECTORS_RELPATH
    table = srgb_text(contrast.compute_linear_table())

    if args.check:
        stale = [] if _same(srgb_path, table) else [SRGB_RELPATH]
        # Vectors are computed with the table the module reads (the committed file when present).
        if not _same(vectors_path, vectors_text(build_vectors(default_fields))):
            stale.append(VECTORS_RELPATH)
        for path in stale:
            print(f"{path.as_posix()}: differs from the generator output; run scripts/gen_contrast_vectors.py")
        if stale:
            return 1
        print("Contrast data is up to date.")
        return 0

    srgb_path.parent.mkdir(parents=True, exist_ok=True)
    srgb_path.write_text(table, encoding="utf-8", newline="\n")
    contrast.linear_table.cache_clear()  # read the file just written
    vectors_path.parent.mkdir(parents=True, exist_ok=True)
    vectors_path.write_text(vectors_text(build_vectors(default_fields)), encoding="utf-8", newline="\n")
    print(f"Wrote {SRGB_RELPATH.as_posix()} and {VECTORS_RELPATH.as_posix()}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
