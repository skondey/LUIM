"""Task 1.3: shared contrast algorithm, derived palette and Contrast_Pairs (design Part B).

Example tests only. Properties 11 and 12 and the Table A/B checks against the committed vectors
file are task 1.4 (``test_contrast_property.py``).
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

from ddi_ai.brand.kit import contrast_ratio, relative_luminance
from ddi_ai.branding import contrast as c
from ddi_ai.branding.derive import CSS_VARIABLES, derive_palette
from ddi_ai.branding.fields import THEME_TOKENS
from ddi_ai.branding.pairs import CONTRAST_PAIRS, check_pairs, contrast_check, evaluate_pairs, pairs_for

REPO = Path(__file__).resolve().parents[2]
DEFAULT_FILE = REPO / "config" / "branding" / "default.json"
SCRIPT = REPO / "scripts" / "gen_contrast_vectors.py"

DEFAULT_FIELDS = json.loads(DEFAULT_FILE.read_text("utf-8"))["fields"]
DEFAULT_TOKENS = {name: DEFAULT_FIELDS[name] for name in THEME_TOKENS}
DEFAULT_TOPICS = DEFAULT_FIELDS["inspiration_topics"]


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gen_contrast_vectors", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- #
# contrast.py
# --------------------------------------------------------------------------- #


def test_table_endpoints_and_size() -> None:
    table = c.compute_linear_table()
    assert len(table) == 256
    assert table[0] == 0.0 and table[255] == 1.0
    assert all(a < b for a, b in zip(table, table[1:]))
    # The table in use (file or computed) holds the same values to within one rounding step.
    assert all(abs(a - b) <= 1e-15 for a, b in zip(c.linear_table(), table))


def test_reference_ratios() -> None:
    assert c.luminance("#ffffff") == 1.0 and c.luminance("#000000") == 0.0
    assert c.ratio("#000000", "#ffffff") == 21.0
    assert c.ratio("#ffffff", "#000000") == 21.0
    assert c.ratio("#777777", "#777777") == 1.0
    assert c.ratio("#EDCF8B", "#070a10") == c.ratio("#070a10", "#edcf8b")
    assert c.ratio_2dp(21.0) == 21.0 and c.ratio_2dp(1.0) == 1.0


def test_ratio_2dp_rounds_down() -> None:
    assert c.ratio_2dp(4.499999) == 4.49
    assert c.ratio_2dp(6.919) == 6.91
    assert c.ratio_2dp(3.07) == 3.07


def test_passes_uses_the_unrounded_ratio() -> None:
    assert c.passes("#000000", "#ffffff", 21.0)
    assert not c.passes("#777777", "#777777", 1.01)


@pytest.mark.parametrize("bad", ["#fff", "070a10", "#070a1g", "", None, (256, 0, 0), (1, 2), (True, 0, 0)])
def test_rejects_malformed_colours(bad: object) -> None:
    with pytest.raises(ValueError):
        c.as_rgb(bad)  # type: ignore[arg-type]


def test_colour_helpers() -> None:
    assert c.parse_hex("#EDCF8B") == (237, 207, 139)
    assert c.to_hex((237, 207, 139)) == "#edcf8b"
    assert c.rgb_triplet("#edcf8b") == "237 207 139"
    assert c.normalise("#AbCdEf") == "#abcdef"


def test_mix_and_over_match_the_part_b_defaults() -> None:
    bg, panel, line = "#070a10", "#10151f", "#252b37"
    assert c.mix(panel, bg, 0.33) == "#0d111a"
    assert c.mix(bg, line, 0.5) == "#161b24"
    assert c.mix("#9099ab", "#f6f3ed", 0.25) == "#aab0bc"
    assert c.mix("#f6f3ed", "#edcf8b", 0.5) == "#f2e1bc"
    assert c.over("#b88b44", 0.25, bg) == "#332a1d"
    assert c.over("#b88b44", 0.5, bg) == "#604b2a"
    assert c.mix(bg, line, 0.0) == bg and c.mix(bg, line, 1.0) == line
    with pytest.raises(ValueError):
        c.mix(bg, line, 1.5)


def test_hsl_conversions() -> None:
    assert c.rgb_to_hsl("#ff0000") == (0.0, 100.0, 50.0)
    assert c.rgb_to_hsl("#0000ff") == (240.0, 100.0, 50.0)
    h, s, _ = c.rgb_to_hsl("#808080")
    assert (h, s) == (0.0, 0.0)
    assert c.hsl_to_rgb(0, 100, 50) == "#ff0000"
    assert c.hsl_to_rgb(240, 100, 50) == "#0000ff"
    assert c.hsl_to_rgb(220, 0, 50) == "#808080"
    for colour in DEFAULT_TOKENS.values():
        assert c.hsl_to_rgb(*c.rgb_to_hsl(colour)) == colour


def test_adjust_to_pass_keeps_a_passing_colour() -> None:
    assert c.adjust_to_pass("#F6F3ED", "#070a10", 4.5) == "#f6f3ed"


def test_adjust_to_pass_returns_none_when_no_lightness_passes() -> None:
    assert c.adjust_to_pass("#777777", "#777777", 7.0) is None
    assert c.adjust_to_pass("#ffffff", "#ffffff", 4.5) is None


@pytest.mark.parametrize(
    ("reference", "surface", "required"),
    [("#687387", "#090d14", 4.5), ("#6c7585", "#090d14", 4.5), ("#776a50", "#070a10", 4.5),
     ("#3a4355", "#10151f", 3.0), ("#252b37", "#10151f", 3.0)],
)
def test_adjust_to_pass_fixes_the_table_b_reference_colours(reference: str, surface: str, required: float) -> None:
    assert not c.passes(reference, surface, required)
    adjusted = c.adjust_to_pass(reference, surface, required)
    assert adjusted is not None and c.passes(adjusted, surface, required)
    assert c.luminance(adjusted) > c.luminance(reference)  # lighter on a dark surface


def test_dim_moves_toward_the_surface() -> None:
    assert c.luminance(c.dim("#9099ab", 15, "#070a10")) < c.luminance("#9099ab")  # dark theme: darker
    assert c.luminance(c.dim("#0423ba", 15, "#f4f7fc")) > c.luminance("#0423ba")  # light theme: lighter


def test_load_linear_table_validates(tmp_path: Path) -> None:
    gen = _load_script()
    good = tmp_path / "good.json"
    good.write_text(gen.srgb_text(c.compute_linear_table()), encoding="utf-8")
    assert c.load_linear_table(good) == c.compute_linear_table()  # 17 digits round-trip exactly

    values = list(c.compute_linear_table())
    for name, data in {
        "short": values[:255],
        "decreasing": values[:10] + [values[8]] + values[11:],
        "bool": [False] + values[1:],
        "range": values[:255] + [1.5],
        "not_a_list": {"0": 0},
    }.items():
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(ValueError):
            c.load_linear_table(path)


# --------------------------------------------------------------------------- #
# kit.py delegation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("a", "b"), [("#000000", "#ffffff"), ("#9099ab", "#070a10"), ("#b88b44", "#252b37"),
                                      ("#081a45", "#e8c547"), ("#777777", "#777777")])
def test_kit_contrast_ratio_delegates(a: str, b: str) -> None:
    assert contrast_ratio(a, b) == c.ratio_2dp(c.ratio(a, b))
    assert relative_luminance(a) == c.luminance(a)


def test_kit_keeps_short_hex() -> None:
    assert contrast_ratio("#fff", "#000") == 21.0
    assert relative_luminance("#FFF") == 1.0


# --------------------------------------------------------------------------- #
# derive.py
# --------------------------------------------------------------------------- #


def test_default_palette_formulas() -> None:
    p = derive_palette(DEFAULT_TOKENS, DEFAULT_TOPICS)
    assert (p.background, p.panel, p.line, p.text, p.muted, p.accent, p.accent_2) == tuple(
        DEFAULT_TOKENS[name] for name in THEME_TOKENS)
    assert p.chrome == "#070a10"
    assert p.panel_to == "#0d111a"
    assert p.hover == p.active_to == "#161b24"
    assert p.nav_text == "#aab0bc"
    assert p.on_accent == "#070a10"
    assert p.active_from == "#332a1d"
    assert p.active_text == "#f2e1bc"
    assert p.active_border == "#604b2a"
    assert p.progress_track == "#252b37"
    assert p.focus == "#edcf8b"
    assert p.toast_bg == "#f2e1bc"


def test_default_palette_adjusted_roles_reach_their_ratio() -> None:
    p = derive_palette(DEFAULT_TOKENS, DEFAULT_TOPICS)
    assert c.passes(p.label, p.background, 4.5)
    assert c.passes(p.label_panel, p.panel, 4.5)
    assert c.passes(p.field_border, p.panel, 3.0)
    assert c.passes(p.danger, p.panel, 4.5)
    assert len(p.topics) == len(DEFAULT_TOPICS)
    for topic, source in zip(p.topics, DEFAULT_TOPICS):
        assert topic.tint == source["tint"]
        assert c.passes(topic.tint_muted, topic.tint, 4.5)


def test_css_variables_cover_every_role_with_rgb_triplets() -> None:
    p = derive_palette(DEFAULT_TOKENS, DEFAULT_TOPICS)
    css = p.css_variables()
    names = [name for name, _ in CSS_VARIABLES]
    assert "--luim-danger" in names and len(names) == len(set(names)) == 23
    assert list(css) == [key for name in names for key in (name, f"{name}-rgb")]
    assert css["--luim-accent"] == "#edcf8b" and css["--luim-accent-rgb"] == "237 207 139"
    for name in names:
        assert css[f"{name}-rgb"] == c.rgb_triplet(css[name])
    cards = p.topic_css_variables()
    assert cards[0]["--tint"] == "#153b5c" and cards[0]["--tint-rgb"] == "21 59 92"
    assert set(cards[0]) == {"--tint", "--tint-rgb", "--tint-muted", "--tint-muted-rgb"}


def test_panel_to_stays_panel_when_a_text_colour_lies_between_the_surfaces() -> None:
    tokens = dict(DEFAULT_TOKENS, panel="#ffffff", muted="#f0f0f0")  # muted between bg and panel
    assert derive_palette(tokens).panel_to == "#ffffff"


def test_derive_rejects_missing_or_malformed_tokens() -> None:
    with pytest.raises(ValueError, match="accent_2"):
        derive_palette({k: v for k, v in DEFAULT_TOKENS.items() if k != "accent_2"})
    with pytest.raises(ValueError, match="panel"):
        derive_palette(dict(DEFAULT_TOKENS, panel="#fff"))
    with pytest.raises(ValueError, match=r"inspiration_topics\[0\]"):
        derive_palette(DEFAULT_TOKENS, [{"label": "x"}])


# --------------------------------------------------------------------------- #
# pairs.py
# --------------------------------------------------------------------------- #


def test_contrast_pairs_match_req_22_4_and_22_5() -> None:
    text = {(p.foreground, p.background) for p in CONTRAST_PAIRS if p.required == 4.5}
    non_text = {(p.foreground, p.background) for p in CONTRAST_PAIRS if p.required == 3.0}
    assert text == {
        ("text", "background"), ("text", "panel"), ("muted", "background"), ("muted", "panel"),
        ("accent", "background"), ("accent", "panel"), ("on_accent", "accent"), ("on_accent", "accent_2"),
        ("active_text", "active_from"), ("active_text", "active_to"),
    }
    assert non_text == {
        ("focus", "background"), ("focus", "panel"), ("field_border", "panel"),
        ("accent_2", "progress_track"), ("accent", "progress_track"),
    }
    assert all((p.kind == "text") == (p.required == 4.5) for p in CONTRAST_PAIRS)


def test_topic_pairs_use_text_on_each_tint() -> None:
    p = derive_palette(DEFAULT_TOKENS, DEFAULT_TOPICS)
    extra = pairs_for(p)[len(CONTRAST_PAIRS):]
    assert [(x.foreground, x.background, x.required) for x in extra] == [
        ("text", f"inspiration_topics[{i}].tint", 4.5) for i in range(len(DEFAULT_TOPICS))]
    results = evaluate_pairs(p)
    assert [r.background_colour for r in results[len(CONTRAST_PAIRS):]] == [t["tint"] for t in DEFAULT_TOPICS]


def test_default_branding_passes_the_contrast_check() -> None:
    assert check_pairs(derive_palette(DEFAULT_TOKENS, DEFAULT_TOPICS)) == []
    assert contrast_check(DEFAULT_TOKENS, DEFAULT_TOPICS) == []


def test_failing_pairs_are_reported_rounded_down() -> None:
    failures = contrast_check(dict(DEFAULT_TOKENS, muted=DEFAULT_TOKENS["background"]))
    by_pair = {(f.foreground, f.background): f for f in failures}
    failure = by_pair[("muted", "background")]
    assert failure.to_dict() == {"foreground": "muted", "background": "background", "ratio": 1.0, "required": 4.5}
    assert ("muted", "panel") in by_pair
    assert all(not f.passes and f.ratio_2dp <= f.ratio for f in failures)
    assert ("text", "background") not in by_pair


# --------------------------------------------------------------------------- #
# scripts/gen_contrast_vectors.py
# --------------------------------------------------------------------------- #


def test_generator_writes_then_checks_clean(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "path", list(sys.path))  # main() prepends --root; undo after the test
    gen = _load_script()
    (tmp_path / "config" / "branding").mkdir(parents=True)
    shutil.copy(DEFAULT_FILE, tmp_path / "config" / "branding" / "default.json")

    assert gen.main(["--check", "--root", str(tmp_path)]) == 1  # nothing committed yet
    assert gen.main(["--root", str(tmp_path)]) == 0
    srgb = json.loads((tmp_path / gen.SRGB_RELPATH).read_text("utf-8"))
    assert len(srgb) == 256
    vectors = json.loads((tmp_path / gen.VECTORS_RELPATH).read_text("utf-8"))
    assert set(vectors["palettes"]) == {"default", "test_org"}
    assert all(p["passes"] for p in vectors["palettes"]["default"]["pairs"])
    assert gen.main(["--check", "--root", str(tmp_path)]) == 0

    vectors_path = tmp_path / gen.VECTORS_RELPATH
    vectors_path.write_text(vectors_path.read_text("utf-8").replace('"seed"', '"seed_x"'), encoding="utf-8")
    assert gen.main(["--check", "--root", str(tmp_path)]) == 1
    assert "contrast_vectors.json: differs" in capsys.readouterr().out


def test_generator_exits_2_without_default_branding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "path", list(sys.path))
    assert _load_script().main(["--root", str(tmp_path)]) == 2
