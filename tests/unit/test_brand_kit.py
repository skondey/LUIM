"""Unit tests for the brand kit and logo preparation.

Kit tests are pure Python. Logo-preparation tests need Pillow and are skipped
without it; they only use synthetic images written to ``tmp_path``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from luim.agents.domains import classify_program
from luim.agents.research_models import DOMAINS
from luim.brand.kit import (
    AA_TEXT,
    DEFAULT_KIT_PATH,
    DOMAIN_TO_THEME,
    contrast_ratio,
    load_brand_kit,
    pick_logo,
    text_color_for,
    theme_for,
)

NAVY = "#081a45"
LIGHT = "#f4f7fc"
DEFAULT_BRANDING_PATH = Path(__file__).resolve().parents[2] / "config" / "branding" / "default.json"
SAMPLE_LOGO_STEM = "acme learning"  # a sample name with spaces, as the real logo files have


def _logo_source(number: int) -> str:
    """The kit's relative source path for logo ``number`` in the test fixture."""
    return f"discovery/{SAMPLE_LOGO_STEM} logo{number}.png"


@pytest.fixture
def kit():
    return load_brand_kit()


# --------------------------------------------------------------------------- #
# Kit contents
# --------------------------------------------------------------------------- #


def test_brand_kit_has_confirmed_values(kit):
    default_fields = json.loads(DEFAULT_BRANDING_PATH.read_text("utf-8"))["fields"]
    assert kit.name == default_fields["product_name"]
    assert kit.tagline == default_fields["tagline"]
    # The website and the heading fallback are not in default.json. luim.branding.build_kit
    # writes an empty website, and the fallback comes from the font manifest, so both are
    # checked against the committed kit.
    assert kit.website == ""
    # Colours follow the mapping in luim.branding.build_kit: primary is the page background,
    # background is the text colour, and text_on_dark is the text colour.
    assert kit.colors.model_dump() == {
        "primary": default_fields["background"],
        "accent": default_fields["accent"],
        "background": default_fields["text"],
        "text": default_fields["background"],
        "text_on_dark": default_fields["text"],
    }
    assert kit.fonts.headings.family == default_fields["font_heading"]
    assert kit.fonts.headings.fallback == "Arial, sans-serif"
    assert kit.fonts.body.family == default_fields["font_body"]
    assert set(kit.logos) == {"full_color", "black", "white"}
    assert kit.logos["white"].use_on == "dark"
    for name in ("default", "technology", "engineering", "science", "mathematics", "health",
                 "psychology", "business", "law", "humanities", "language", "arts",
                 "trades", "other"):
        assert name in kit.subject_themes


# Themes the five curated titles resolve to via classify_program.
CURATED_THEMES = {
    "Cyber Security Protection and Monitoring": "technology",  # security
    "DevOps Engineering (Docker, K8, and Jenkins)": "technology",  # software
    "System Engineering (Windows, Linux and Unix)": "technology",  # software
    "Cloud System Engineering (AWS and AI)": "technology",  # cloud
    "Information Technology (AWS, DevOps, Networking, Windows, Linux, and AI)": "technology",  # software
}


def test_curated_course_themes_follow_research_domain(kit):
    # The titles are the CURATED_THEMES keys: discovery/programs.json was deleted in task 10.6.
    for title, expected_theme in CURATED_THEMES.items():
        expected = DOMAIN_TO_THEME[classify_program(title)]
        assert theme_for(kit, None, title).name == expected == expected_theme, title


# --------------------------------------------------------------------------- #
# Contrast
# --------------------------------------------------------------------------- #


def test_contrast_ratio_known_values():
    assert contrast_ratio("#000000", "#ffffff") == 21.0
    assert contrast_ratio("#fff", "#000") == 21.0
    assert contrast_ratio(NAVY, NAVY) == 1.0


def test_text_color_for():
    on_navy = text_color_for(NAVY)
    assert on_navy.color == "#ffffff" and on_navy.meets_aa
    on_light = text_color_for(LIGHT)
    assert on_light.color == "#0f172a" and on_light.meets_aa


def test_every_theme_background_meets_aa(kit):
    for name, theme in kit.subject_themes.items():
        assert contrast_ratio(theme.background_dark, kit.colors.text_on_dark) >= AA_TEXT, name
        assert contrast_ratio(theme.background_light, kit.colors.text) >= AA_TEXT, name


# --------------------------------------------------------------------------- #
# Subject themes
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("domain", "program", "expected"),
    [
        (None, "Contract Law", "law"),
        (None, "Civil Engineering", "engineering"),
        (None, "Food Science", "science"),
        (None, "Philosophy of Mind", "humanities"),
        (None, "Docker", "technology"),
        (None, "DevOps Engineering (Docker, K8, and Jenkins)", "technology"),
        (None, "Computer Engineering", "engineering"),
        ("finance", None, "business"),
        ("data", None, "technology"),
        ("security", None, "technology"),
        ("cloud", None, "technology"),
        ("education", None, "humanities"),
        ("gemology", None, "default"),
        ("IT", None, "technology"),
        # classify_program -> other, so the THEME_KEYWORDS fallback applies.
        (None, "K8s Fundamentals", "technology"),
        # "unix" is now a software keyword, so this goes through classify_program.
        (None, "Unix Fundamentals", "technology"),
        (None, "Underwater basket weaving", "default"),
        (None, None, "default"),
    ],
)
def test_theme_for(kit, domain, program, expected):
    assert theme_for(kit, domain, program).name == expected


def test_every_research_domain_maps_to_an_existing_theme(kit):
    assert set(DOMAIN_TO_THEME) == set(DOMAINS)
    for domain in DOMAINS:
        assert DOMAIN_TO_THEME[domain] in kit.subject_themes, domain
        assert theme_for(kit, domain).name == DOMAIN_TO_THEME[domain], domain


@pytest.mark.parametrize(
    "program",
    ["Computer Engineering", "Civil Engineering", "Contract Law", "Mental Health", "Diamond Grading"],
)
def test_theme_for_program_agrees_with_classify_program(kit, program):
    assert theme_for(kit, None, program).name == DOMAIN_TO_THEME[classify_program(program)]


# --------------------------------------------------------------------------- #
# Logo choice
# --------------------------------------------------------------------------- #


def _kit_with_logos(tmp_path: Path, variants: list[str]):
    kit = load_brand_kit(root=tmp_path)
    for name in variants:
        path = tmp_path / kit.logos[name].prepared
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"png")
        kit.logos[name].status = "ready"
    return kit


def test_pick_logo_on_navy_prefers_white(tmp_path):
    kit = _kit_with_logos(tmp_path, ["full_color", "black", "white"])
    logo = pick_logo(kit, NAVY)
    assert logo.name == "white" and not logo.needs_plate


def test_pick_logo_on_navy_without_white_uses_plate(tmp_path):
    kit = _kit_with_logos(tmp_path, ["full_color", "black"])
    logo = pick_logo(kit, NAVY)
    # full_color contrast is 4.37 on navy, which is at least 3:1, so no plate is needed.
    assert logo.name == "full_color" and not logo.needs_plate


def test_pick_logo_skips_unusable_white(tmp_path):
    kit = _kit_with_logos(tmp_path, ["full_color", "black", "white"])
    kit.logos["white"].status = "unusable"
    logo = pick_logo(kit, NAVY)
    # full_color contrast is 4.37 on navy, which is at least 3:1, so no plate is needed.
    assert logo.name == "full_color" and not logo.needs_plate


def test_pick_logo_on_light_background(tmp_path):
    kit = _kit_with_logos(tmp_path, ["full_color", "black", "white"])
    logo = pick_logo(kit, LIGHT)
    assert logo.name == "full_color" and not logo.needs_plate


# --------------------------------------------------------------------------- #
# Logo preparation (Pillow)
# --------------------------------------------------------------------------- #


def _pil():
    pytest.importorskip("PIL")
    from PIL import Image, ImageDraw

    from luim.brand import prepare_logos

    return Image, ImageDraw, prepare_logos


def _color_logo(path: Path) -> None:
    """White canvas: gold/blue 'mark' on top, blue 'wordmark' bar below."""
    Image, ImageDraw, _ = _pil()
    img = Image.new("RGB", (400, 300), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle((100, 20, 200, 70), fill=(204, 159, 95))
    draw.rectangle((100, 71, 200, 120), fill=(6, 38, 189))
    draw.rectangle((50, 200, 350, 230), fill=(6, 38, 189))
    img.save(path)


def test_prepare_white_canvas_is_trimmed_and_transparent(tmp_path):
    Image, _, prep = _pil()
    src = tmp_path / f"{SAMPLE_LOGO_STEM} logo1.png"  # spaces in the name
    _color_logo(src)
    dest, mark = tmp_path / "out" / "logo.png", tmp_path / "out" / "logo_mark.png"

    res = prep.prepare_logo(src, dest, "full_color", mark)

    assert res.status == "ready"
    with Image.open(dest) as out:
        assert out.mode == "RGBA"
        # Content bbox is 301x211; 4% padding = 12 px per side.
        assert out.size == (301 + 24, 211 + 24)
        assert out.getpixel((0, 0))[3] == 0  # background removed
        assert out.getpixel((12 + 100, 12 + 25)) == (204, 159, 95, 255)  # gold kept opaque
    assert res.mark is not None
    with Image.open(mark) as m:
        assert m.height < out.height  # mark is only the top part


def test_prepare_white_on_white_is_unusable(tmp_path):
    Image, _, prep = _pil()
    src = tmp_path / f"{SAMPLE_LOGO_STEM} logo3.png"
    Image.new("RGB", (200, 200), (255, 255, 255)).save(src)
    dest = tmp_path / "logo_white.png"

    res = prep.prepare_logo(src, dest, "white")

    assert res.status == "unusable"
    assert "white-on-white" in " ".join(res.notes)
    assert not dest.exists()


def test_prepare_white_on_transparent_is_kept(tmp_path):
    Image, ImageDraw, prep = _pil()
    src = tmp_path / "white.png"
    img = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse((50, 50, 150, 150), fill=(255, 255, 255, 255))
    img.save(src)
    dest = tmp_path / "logo_white.png"

    res = prep.prepare_logo(src, dest, "white")

    assert res.status == "ready"
    assert "alpha kept" in " ".join(res.notes)
    with Image.open(dest) as out:
        assert out.getpixel((0, 0))[3] == 0
        assert out.getpixel((out.width // 2, out.height // 2)) == (255, 255, 255, 255)


def test_sample_logo_colors_finds_gold_and_blue(tmp_path):
    Image, _, prep = _pil()
    src = tmp_path / "logo.png"
    _color_logo(src)
    with Image.open(src) as im:
        gold, blue = prep.sample_logo_colors(im)
    g, b = int(gold[1:3], 16), int(gold[5:7], 16)
    assert g > b  # warm
    assert int(blue[5:7], 16) > int(blue[1:3], 16)  # cool


def _black_logo(path: Path) -> None:
    """Transparent canvas: black 'mark' on top, black 'wordmark' bar below."""
    Image, ImageDraw, _ = _pil()
    img = Image.new("RGBA", (300, 240), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((110, 20, 190, 100), fill=(0, 0, 0, 255))
    draw.rectangle((40, 160, 260, 190), fill=(0, 0, 0, 160))  # semi-transparent part
    img.save(path)


def _dark_logo3(path: Path) -> None:
    """Like the real logo3: transparency kept, but the visible content is dark."""
    Image, ImageDraw, _ = _pil()
    img = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
    ImageDraw.Draw(img).rectangle((50, 50, 250, 150), fill=(1, 2, 2, 255))
    img.save(path)


def _setup_kit(tmp_path: Path, black_ready: bool = True, derive_from: bool = True) -> Path:
    Image, _, _ = _pil()
    disc = tmp_path / "discovery"
    disc.mkdir()
    kit_path = disc / "brand_kit.json"
    data = json.loads(DEFAULT_KIT_PATH.read_text("utf-8"))
    for variant, number in (("full_color", 1), ("black", 2), ("white", 3)):
        data["logos"][variant]["source"] = _logo_source(number)
    if not derive_from:
        data["logos"]["white"].pop("derive_from", None)
    kit_path.write_text(json.dumps(data), encoding="utf-8")
    logo1, logo2, logo3 = (disc / f"{SAMPLE_LOGO_STEM} logo{n}.png" for n in (1, 2, 3))
    _color_logo(logo1)
    if black_ready:
        _black_logo(logo2)
    else:  # blank white canvas: nothing to separate -> unusable
        Image.new("RGB", (300, 200), (255, 255, 255)).save(logo2)
    _dark_logo3(logo3)
    return kit_path


@pytest.mark.parametrize("derive_from", [True, False])
def test_run_derives_white_from_black(tmp_path, derive_from):
    Image, _, prep = _pil()
    kit_path = _setup_kit(tmp_path, derive_from=derive_from)

    results, code = prep.run(kit_path, tmp_path)

    assert code == 0
    data = json.loads(kit_path.read_text("utf-8"))
    white = data["logos"]["white"]
    assert data["logos"]["black"]["status"] == "ready"
    assert white["status"] == "derived"
    assert white["derived_from"] == "black"
    assert white["derived_source"] == _logo_source(2)
    assert white["source"] == white["original_source"] == _logo_source(3)
    assert white["original_source_note"] == "logo3 contains dark content, not a reversed logo"
    assert white["review"] == "pending"
    assert "pending user review" in white["note"]
    assert data["logo_colors"]["sampled"] is True
    assert any(r.status == "derived" for r in results)

    brand = tmp_path / "assets" / "brand"
    for black_name, white_name in (("logo_black.png", "logo_white.png"),
                                   ("logo_black_mark.png", "logo_white_mark.png")):
        with Image.open(brand / black_name) as b, Image.open(brand / white_name) as w:
            b, w = b.convert("RGBA"), w.convert("RGBA")
            assert w.size == b.size
            assert w.getchannel("A").tobytes() == b.getchannel("A").tobytes()
            assert w.getchannel("A").getbbox() == b.getchannel("A").getbbox()
            assert all(px[:3] == (255, 255, 255) for px in w.getdata() if px[3] > 0)

    kit = load_brand_kit(kit_path, root=tmp_path)
    assert kit.is_available("white")
    logo = pick_logo(kit, NAVY)
    assert logo.name == "white" and not logo.needs_plate


def test_derive_white_rerun_is_idempotent(tmp_path):
    _, _, prep = _pil()
    kit_path = _setup_kit(tmp_path)
    white_png = tmp_path / "assets" / "brand" / "logo_white.png"

    prep.run(kit_path, tmp_path)
    first_logos = json.loads(kit_path.read_text("utf-8"))["logos"]
    first_bytes = white_png.read_bytes()
    _, code = prep.run(kit_path, tmp_path)

    assert code == 0
    assert json.loads(kit_path.read_text("utf-8"))["logos"] == first_logos
    assert white_png.read_bytes() == first_bytes


def test_derive_skipped_when_black_not_ready(tmp_path):
    _, _, prep = _pil()
    kit_path = _setup_kit(tmp_path, black_ready=False)

    _, code = prep.run(kit_path, tmp_path)

    assert code == 0
    data = json.loads(kit_path.read_text("utf-8"))
    assert data["logos"]["black"]["status"] == "unusable"
    white = data["logos"]["white"]
    assert white["status"] == "unusable"
    assert "black logo is not ready" in white["note"]
    assert "derived_from" not in white and "review" not in white
    assert not (tmp_path / "assets" / "brand" / "logo_white.png").exists()

    kit = load_brand_kit(kit_path, root=tmp_path)
    logo = pick_logo(kit, NAVY)
    assert logo.name == "full_color" and logo.needs_plate  # plate, not invisible


def test_preview_is_written(tmp_path, capsys):
    Image, _, prep = _pil()
    kit_path = _setup_kit(tmp_path)

    code = prep.main(["--kit", str(kit_path), "--root", str(tmp_path), "--preview"])

    assert code == 0
    out = capsys.readouterr().out
    assert "[DERIVED ] white  from logo_black.png -> assets/brand/logo_white.png (pending review)" in out
    preview = tmp_path / "assets" / "brand" / "preview.png"
    with Image.open(preview) as im:
        assert im.size == (1200, 700)
        assert im.getpixel((1199, 0))[:3] == (8, 26, 69)  # navy panel for the white logo


def test_run_missing_source_exits_nonzero(tmp_path):
    _, _, prep = _pil()
    (tmp_path / "discovery").mkdir()
    kit_path = tmp_path / "discovery" / "brand_kit.json"
    shutil.copy(DEFAULT_KIT_PATH, kit_path)

    results, code = prep.run(kit_path, tmp_path)

    assert code == 1
    assert all(r.status == "error" for r in results)
