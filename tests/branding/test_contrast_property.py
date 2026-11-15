"""Task 1.4: contrast properties and the shared-vector checks (design Part B, Testing Strategy).

- Property 11 (contrast computation model) and Property 12 (lightness adjustment) run over
  generated colours with Hypothesis.
- The example tests assert every entry of ``tests/fixtures/branding/contrast_vectors.json``
  (the Python side of Property 11; vitest asserts the same file for TypeScript), Tables A and B
  of design Part B from that file, and that ``scripts/gen_contrast_vectors.py --check`` passes.

The vectors file and ``config/branding/srgb_linear.json`` are written by the operator at
checkpoint 6 (``scripts/gen_contrast_vectors.py``). Until then the file-based tests skip and say
so. Ratios are never hard-coded here: the design states that generated values win over the
hand-computed Tables A and B, so the tests compare the file against the implementation and check
the table structure (which pairs, which required ratio, pass or fail) instead.

**Validates: Requirements 3.3, 22.8, 22.9, 29.2**
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.brand.kit import contrast_ratio
from ddi_ai.branding import contrast as c
from ddi_ai.branding.derive import derive_palette
from ddi_ai.branding.fields import THEME_TOKENS
from ddi_ai.branding.pairs import evaluate_pairs, pairs_for

REPO = Path(__file__).resolve().parents[2]
DEFAULT_FILE = REPO / "config" / "branding" / "default.json"
SCRIPT = REPO / "scripts" / "gen_contrast_vectors.py"
VECTORS_FILE = REPO / "tests" / "fixtures" / "branding" / "contrast_vectors.json"
SRGB_FILE = REPO / "config" / "branding" / "srgb_linear.json"

DEFAULT_FIELDS = json.loads(DEFAULT_FILE.read_text("utf-8"))["fields"]
DEFAULT_TOKENS = {name: DEFAULT_FIELDS[name] for name in THEME_TOKENS}
DEFAULT_TINTS = [topic["tint"] for topic in DEFAULT_FIELDS["inspiration_topics"]]

NOT_GENERATED = (
    "{name} is not committed yet; the operator writes it at checkpoint 6 with "
    r"'.\.venv\Scripts\python.exe scripts\gen_contrast_vectors.py'"
)


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gen_contrast_vectors", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _require_generated_files() -> None:
    for path in (SRGB_FILE, VECTORS_FILE):
        if not path.is_file():
            pytest.skip(NOT_GENERATED.format(name=path.relative_to(REPO).as_posix()))


@pytest.fixture(scope="module")
def vectors() -> dict[str, Any]:
    _require_generated_files()
    return json.loads(VECTORS_FILE.read_text("utf-8"))


# --------------------------------------------------------------------------- #
# Generators
# --------------------------------------------------------------------------- #


def _hex(value: int, upper: bool) -> str:
    text = f"#{value:06x}"
    return text.upper() if upper else text


# "#rrggbb" in either letter case; the contrast module accepts both (Req 22.1).
colours = st.builds(_hex, st.integers(min_value=0, max_value=0xFFFFFF), st.booleans())

token_sets = st.fixed_dictionaries({name: colours for name in THEME_TOKENS})

minimums = st.one_of(
    st.sampled_from((c.NON_TEXT_MIN, c.TEXT_MIN, 7.0)),
    st.floats(min_value=1.0, max_value=21.0, allow_nan=False, allow_infinity=False),
)


# --------------------------------------------------------------------------- #
# Property 11
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 11: Contrast computation model
@settings(max_examples=100, deadline=None)
@given(a=colours, b=colours, tokens=token_sets, tints=st.lists(colours, max_size=4))
def test_property_11_contrast_computation_model(
    a: str, b: str, tokens: dict[str, str], tints: list[str]
) -> None:
    """**Validates: Requirements 22.8, 22.9**"""
    raw = c.ratio(a, b)
    reported = c.ratio_2dp(raw)

    # Symmetric, both unrounded and reported.
    assert c.ratio(b, a) == raw
    assert c.ratio_2dp(c.ratio(b, a)) == reported
    # In [1, 21]; the report is the ratio rounded down to 2 decimal places (decision k).
    assert 1.0 <= raw <= 21.0
    assert 1.0 <= reported <= 21.0
    assert reported == pytest.approx(raw, abs=0.01)
    assert round(reported * 100) / 100 == reported  # at most 2 decimal places
    # Identical colours (in any letter case) give 1.
    assert c.ratio(a, a.swapcase()) == 1.0
    assert c.ratio_2dp(c.ratio(a, a)) == 1.0
    # Letter case does not change the result.
    assert c.ratio(a.lower(), b.upper()) == raw
    # Pass or fail uses the unrounded value.
    assert c.passes(a, b, raw)
    # The Brand_Kit reports the same value (Req 22.9).
    assert contrast_ratio(a, b) == reported

    # Every Contrast_Pair of a derived palette is scored with the same model, so the
    # Branding_Service, the Branding_Editor and the video pipeline agree (Req 22.8, 22.9).
    palette = derive_palette(tokens, tints)
    assert derive_palette(tokens, tints) == palette  # pure and deterministic
    results = evaluate_pairs(palette)
    assert len(results) == len(pairs_for(palette))
    for result in results:
        assert result.ratio == c.ratio(result.foreground_colour, result.background_colour)
        assert result.ratio_2dp == contrast_ratio(result.foreground_colour, result.background_colour)
        assert result.passes == (result.ratio >= result.required)


def test_black_on_white_is_21() -> None:
    assert c.ratio("#000000", "#ffffff") == 21.0
    assert contrast_ratio("#FFFFFF", "#000000") == 21.0


# --------------------------------------------------------------------------- #
# Property 12
# --------------------------------------------------------------------------- #


def _candidate(h: float, s: float, lightness: float, step: int, k: int) -> str:
    """The k-th candidate of the Req 29.2 procedure: lightness moved k points, clamped to [0, 100]."""
    return c.hsl_to_rgb(h, s, min(100.0, max(0.0, lightness + step * k)))


# Enough steps to reach the clamp from any starting lightness in [0, 100].
MAX_STEPS = 101


# Feature: luim-rebrand-and-custom-branding, Property 12: Lightness adjustment
@settings(max_examples=100, deadline=None)
@given(fg=colours, bg=colours, minimum=minimums)
def test_property_12_lightness_adjustment(fg: str, bg: str, minimum: float) -> None:
    """**Validates: Requirements 29.2**"""
    result = c.adjust_to_pass(fg, bg, minimum)

    if c.passes(fg, bg, minimum):
        assert result == c.normalise(fg)  # unchanged (lower-case form)
        return

    h, s, lightness = c.rgb_to_hsl(fg)
    # The contrast-raising direction: up when fg is at least as luminous as bg, down otherwise.
    step = 1 if c.luminance(fg) >= c.luminance(bg) else -1
    candidates = [_candidate(h, s, lightness, step, k) for k in range(1, MAX_STEPS + 1)]

    if result is None:
        # No lightness in that direction passes, up to and including the clamp.
        assert not any(c.passes(x, bg, minimum) for x in candidates)
        return

    # It passes and raises contrast in the stated direction.
    assert c.passes(result, bg, minimum)
    assert c.ratio(result, bg) > c.ratio(fg, bg)
    if step == 1:
        assert c.luminance(result) >= c.luminance(fg)
    else:
        assert c.luminance(result) <= c.luminance(fg)

    # Same hue and saturation within 8-bit rounding: it is the input's (H, S) at a lightness a
    # whole number of points away; and that number is the smallest one that passes.
    assert result in candidates
    k = candidates.index(result) + 1
    assert not any(c.passes(x, bg, minimum) for x in candidates[: k - 1])


# --------------------------------------------------------------------------- #
# Shared vectors: every entry (Python side of Property 11)
# --------------------------------------------------------------------------- #


def test_linear_table_file_matches_the_formula() -> None:
    _require_generated_files()
    assert c.load_linear_table(SRGB_FILE) == c.compute_linear_table()
    assert c.linear_table() == c.load_linear_table(SRGB_FILE)  # the module reads the file


def test_every_pair_vector(vectors: dict[str, Any]) -> None:
    assert vectors["pairs"]
    for v in vectors["pairs"]:
        assert c.luminance(v["a"]) == v["luminance_a"], v
        assert c.luminance(v["b"]) == v["luminance_b"], v
        assert c.ratio(v["a"], v["b"]) == v["ratio"], v
        assert c.ratio_2dp(v["ratio"]) == v["ratio_2dp"], v
        assert contrast_ratio(v["a"], v["b"]) == v["ratio_2dp"], v


def test_every_adjust_to_pass_vector(vectors: dict[str, Any]) -> None:
    assert vectors["adjust_to_pass"]
    for v in vectors["adjust_to_pass"]:
        assert c.adjust_to_pass(v["fg"], v["bg"], v["minimum"]) == v["result"], v


def test_every_dim_mix_and_hsl_vector(vectors: dict[str, Any]) -> None:
    for v in vectors["dim"]:
        assert c.dim(v["colour"], v["points"], v["surface"]) == v["result"], v
    for v in vectors["mix"]:
        assert c.mix(v["a"], v["b"], v["t"]) == v["mix"], v
        assert c.over(v["a"], v["t"], v["b"]) == v["over"], v
    for v in vectors["hsl"]:
        hsl = c.rgb_to_hsl(v["colour"])
        assert list(hsl) == v["hsl"], v
        assert c.hsl_to_rgb(*hsl) == v["round_trip"], v


@pytest.mark.parametrize("name", ["default", "test_org"])
def test_every_palette_vector(vectors: dict[str, Any], name: str) -> None:
    entry = vectors["palettes"][name]
    palette = derive_palette(entry["tokens"], entry["topics"])
    assert palette.to_dict() == entry["palette"]
    assert palette.css_variables() == entry["css_variables"]
    assert palette.topic_css_variables() == entry["topic_css_variables"]
    computed = [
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
    ]
    assert computed == entry["pairs"]


# --------------------------------------------------------------------------- #
# Table A: Default_Branding pairs
# --------------------------------------------------------------------------- #

# Rows of design Table A as (foreground role, background role, required ratio). Topic rows
# are added per Default tint.
TABLE_A_FIXED: set[tuple[str, str, float]] = {
    ("text", "background", 4.5), ("text", "panel", 4.5),
    ("muted", "background", 4.5), ("muted", "panel", 4.5),
    ("accent", "background", 4.5), ("accent", "panel", 4.5),
    ("on_accent", "accent", 4.5), ("on_accent", "accent_2", 4.5),
    ("active_text", "active_from", 4.5), ("active_text", "active_to", 4.5),
    ("focus", "background", 3.0), ("focus", "panel", 3.0),
    ("field_border", "panel", 3.0),
    ("accent_2", "progress_track", 3.0), ("accent", "progress_track", 3.0),
}


def test_table_a_default_branding_pairs(vectors: dict[str, Any]) -> None:
    entry = vectors["palettes"]["default"]
    # The file was generated from the current Default_Branding.
    assert entry["tokens"] == DEFAULT_TOKENS
    assert entry["topics"] == DEFAULT_TINTS

    expected = TABLE_A_FIXED | {
        ("text", f"inspiration_topics[{i}].tint", 4.5) for i in range(len(DEFAULT_TINTS))
    }
    rows = entry["pairs"]
    assert {(p["foreground"], p["background"], p["required"]) for p in rows} == expected
    assert len(rows) == len(expected)

    # Primary-button text is the background colour (Table A, "--luim-on-accent = background").
    assert entry["palette"]["on_accent"] == entry["palette"]["background"]

    for p in rows:
        # Each reported ratio is the generated value for the row's colours, rounded down.
        assert p["ratio"] == c.ratio(p["foreground_colour"], p["background_colour"]), p
        assert p["ratio_2dp"] == c.ratio_2dp(p["ratio"]), p
        # No Theme_Token and no topic tint needs adjustment: Req 3.3's exception list is empty.
        assert p["passes"] and p["ratio"] >= p["required"], p


# --------------------------------------------------------------------------- #
# Table B: reference colours that fail (Req 29.2)
# --------------------------------------------------------------------------- #

# (reference colour, surface, required ratio, rendered Default role, that role's surface role)
TABLE_B_ROWS: tuple[tuple[str, str, float, str, str], ...] = (
    ("#687387", "#090d14", 4.5, "label", "background"),  # nav label
    ("#6c7585", "#090d14", 4.5, "label", "background"),  # footer
    ("#6c7585", "#070a10", 4.5, "label", "background"),
    ("#776a50", "#070a10", 4.5, "label", "background"),  # quote attribution
    ("#3a4355", "#10151f", 3.0, "field_border", "panel"),  # input border
    ("#252b37", "#10151f", 3.0, "field_border", "panel"),  # select border
)


def test_table_b_reference_colours(vectors: dict[str, Any]) -> None:
    rows = vectors["table_b"]
    assert [(r["reference"], r["surface"], r["required"]) for r in rows] == [
        row[:3] for row in TABLE_B_ROWS
    ]
    palette = vectors["palettes"]["default"]["palette"]

    for r, (reference, surface, required, role, role_surface) in zip(rows, TABLE_B_ROWS):
        # The reference colour fails ("Ratio before").
        assert not c.passes(reference, surface, required), r
        assert r["ratio_before"] == c.ratio_2dp(c.ratio(reference, surface)), r
        assert r["ratio_before"] < required, r

        # The 29.2 procedure applied to the reference colour finds a passing lightness: the
        # reference's hue and saturation, a whole number of points lighter on these dark surfaces.
        adjusted = r["adjusted"]
        assert adjusted is not None and adjusted == c.adjust_to_pass(reference, surface, required), r
        assert c.passes(adjusted, surface, required), r
        assert r["ratio_after"] == c.ratio_2dp(c.ratio(adjusted, surface)), r
        assert r["ratio_after"] >= required, r
        h, s, lightness = c.rgb_to_hsl(reference)
        assert adjusted in [_candidate(h, s, lightness, 1, k) for k in range(1, MAX_STEPS + 1)], r

        # The colour the Default derivation renders in its place passes on its surface.
        assert c.passes(palette[role], palette[role_surface], required), r


# --------------------------------------------------------------------------- #
# scripts/gen_contrast_vectors.py --check
# --------------------------------------------------------------------------- #


def test_gen_contrast_vectors_check_passes(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _require_generated_files()
    monkeypatch.setattr(sys, "path", list(sys.path))  # main() prepends --root; undo after the test
    assert _load_script().main(["--check", "--root", str(REPO)]) == 0, capsys.readouterr().out
