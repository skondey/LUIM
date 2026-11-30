"""Task 9.5: render branding tests (design Part G and Testing Strategy; Requirements 1.9, 27.1-27.13, 32.4, 33.8).

The four Req 33.8 render runs use the real video pipeline offline: the fake TTS narrates a fixture
lesson (``VoiceProducer`` with ``FakeVoiceProvider``), and ``VideoProducer.produce`` renders it in
dry-run mode, so no ffmpeg runs. A spy on ``VideoProducer._slide`` records every ``SlideRender``.
Assertions are OCR-free:

- ``SlideRender.visible_text`` holds the names, taglines and lesson titles a slide draws.
- A difference hash (dHash) of the Logo region of each title card, outro and thumbnail is compared
  with the same slide drawn again with each candidate Logo. Only the Logo changes between the
  renders, so the hash of the run must match the expected candidate and not the other one.

The plate rule (Req 27.13) is checked on the rendered pixels: a white plate is drawn in the Logo
region exactly when the Logo's blue reaches less than 3:1 against the background under it.

Logos are synthetic (``tests/fixtures/branding/logos.py``). The base Brand_Kit is built into the
test's temporary directory, so the committed ``discovery/brand_kit.json`` and ``assets/brand/`` are
neither read nor written.

**Validates: Requirements 1.9, 27.1-27.13, 32.4, 33.8**
"""

from __future__ import annotations

import asyncio
import dataclasses
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageColor, ImageDraw, ImageStat

from luim.agents.scriptwriter import LessonScriptDocument, script_keys
from luim.agents.thumbnail_designer import FORMATS, RenderedThumbnail, compose_thumbnail
from luim.agents.video_producer import VideoProducer
from luim.agents.voice_producer import VoiceProducer
from luim.brand.kit import BrandKit, SubjectTheme, contrast_ratio
from luim.branding.assets import first_frame
from luim.branding.defaults import DefaultBranding, load_default_branding
from luim.branding.render import default_render_snapshot, fontset_for, kit_for_run
from luim.branding.store import InMemoryBrandingStore
from luim.config.schema import VideoSection
from luim.models.run import GenerationRun
from luim.storage.files import LocalFileStorage
from luim.video_pipeline.slides import FONTS_DIR, MARGIN, WIDTH, SlideRender
from luim.voice_engine.providers.base import StockVoice
from luim.voice_engine.providers.fake import FAKE_STOCK_VOICE_ID, FakeVoiceProvider
from tests.fixtures.branding.logos import png_bytes, transparent_logo
from tests.fixtures.branding.render_runs import (
    OWNER_ID,
    base_kit,
    capture,
    stored_image_bytes,
    stored_org,
    write_org,
    write_override,
)

RUN_ID = "22222222-2222-4222-8222-222222222222"
SLUG, LESSON = "docker", "s01e01"

# Org_Branding and User_Branding_Override values used by the render runs. They differ from the
# Default_Branding values (Luim, "Learn. Explore. Master.") so that a stale value shows up.
ORG_NAME = "Org Academy"
ORG_TAGLINE = "Org tagline for renders"
OVERRIDE_NAME = "Override Name"
OVERRIDE_TAGLINE = "Override tagline"
DEFAULT_NAME = "Luim"
DEFAULT_TAGLINE = "Learn. Explore. Master."

ORG_LOGO = png_bytes(transparent_logo(200, 80))  # partial alpha, differs from the starfield Default Logo


def _bright_logo_png() -> bytes:
    """A synthetic opaque Logo: a white block with a black diamond. Its shape and brightness differ from the gold Logos."""
    image = Image.new("RGB", (120, 60), (255, 255, 255))
    ImageDraw.Draw(image).polygon([(60, 6), (114, 30), (60, 54), (6, 30)], fill=(0, 0, 0))
    return png_bytes(image)


USER_LOGO = _bright_logo_png()  # a third synthetic Logo for the user's override

# Logo boxes of the slide templates (luim.video_pipeline.slides: render_title_card, render_outro).
TITLE_LOGO_BOX = (WIDTH - MARGIN - 420, 70, WIDTH - MARGIN, 210)
OUTRO_LOGO_BOX = (WIDTH // 2 - 360, 150, WIDTH // 2 + 360, 470)
LOGO_HALO = 24  # the plate pads the Logo by 16 px; the hashed region is the box plus this halo

HASH_SIDE = 16  # dHash bits: HASH_SIDE x HASH_SIDE
MATCH_MAX_DISTANCE = 4  # hashes of the same Logo on the same slide (out of 256 bits)
MISMATCH_MIN_DISTANCE = 16  # hashes of a different Logo on the same slide
PLATE_PIXELS = 1000  # pure white pixels in the Logo box that show a plate (its ring alone is ~10,000)

LEGACY_TEXT = (
    re.compile(r"desert[ _-]?diamond|discovery[ _-]?and[ _-]?pursuit", re.IGNORECASE),
    re.compile(r"DDI-A[Ii]"),
)

_ORIGINAL_SLIDE = VideoProducer._slide  # the real slide renderer, before any spy replaces it


# --------------------------------------------------------------------------- #
# Fixtures and lesson
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def default_kit(default_branding_tree: Any, tmp_path_factory: pytest.TempPathFactory) -> tuple[DefaultBranding, BrandKit]:
    """The Default_Branding of the test tree and the base Brand_Kit built from it (in a temp directory)."""
    default = load_default_branding(default_branding_tree.default_file, default_branding_tree.asset_root)
    return default, base_kit(default, tmp_path_factory.mktemp("render_branding_kit") / "kit")


def course_script() -> LessonScriptDocument:
    """A three-slide lesson (title card, concept, outro comes from the producer) with fixed text."""
    names = ("title_card", "concept", "summary")
    sections: list[dict[str, Any]] = []
    t = 0.0
    for i, name in enumerate(names, start=1):
        sections.append(
            {
                "id": f"shot_{i:02d}",
                "section": name,
                "shot": "slide",
                "attrs": {},
                "start_seconds": t,
                "end_seconds": t + 3.0,
                "narration": f"Sentence one of part {i}. Here is a second, slightly longer sentence for part {i}.",
                "word_count": 16,
                "samples": [],
            }
        )
        t += 3.0
    return LessonScriptDocument.model_validate(
        {
            "course_slug": SLUG,
            "course_title": "Docker Fundamentals",
            "lesson_id": LESSON,
            "lesson_title": "Running your first container",
            "lesson_type": "hands_on",
            "template": "hands_on",
            "domain": "software",
            "technical": True,
            "physical_skill": False,
            "words_per_minute": 150,
            "planned_seconds": 9,
            "estimated_seconds": t,
            "sections": sections,
        }
    )


@dataclass(frozen=True)
class SlideCall:
    """One call of the slide renderer, with the arguments it was given and what it drew."""

    producer: VideoProducer
    style: Any
    script: LessonScriptDocument
    section: Any
    entry: Any
    clip: Any
    index: int
    total: int
    render: SlideRender

    @property
    def template(self) -> str:
        return str(self.clip.template)


def render_lesson(storage: LocalFileStorage, kit: BrandKit, monkeypatch: pytest.MonkeyPatch) -> list[SlideCall]:
    """Narrate the fixture lesson with the fake TTS, then render it in dry-run mode with ``kit``."""
    script = course_script()
    storage.save(script_keys(SLUG, LESSON)[1], script.to_json().encode("utf-8"))
    voice = StockVoice(provider="fake", voice_id=FAKE_STOCK_VOICE_ID)
    asyncio.run(VoiceProducer(FakeVoiceProvider(tone=True), storage, crossfade=False).produce(script, voice))

    calls: list[SlideCall] = []

    def recording(producer: VideoProducer, style: Any, script_: Any, section: Any, entry: Any, clip: Any,
                  index: int = 0, total: int = 0) -> SlideRender:  # fmt: skip
        render = _ORIGINAL_SLIDE(producer, style, script_, section, entry, clip, index, total)
        calls.append(SlideCall(producer, style, script_, section, entry, clip, index, total, render))
        return render

    monkeypatch.setattr(VideoProducer, "_slide", recording)
    VideoProducer(storage, VideoSection(), kit=kit, dry_run=True).produce(SLUG, LESSON)
    return calls


def only(calls: list[SlideCall], template: str) -> SlideCall:
    matches = [call for call in calls if call.template == template]
    assert len(matches) == 1, f"expected one {template} slide, found {len(matches)}"
    return matches[0]


def all_text(calls: list[SlideCall]) -> str:
    return "\n".join(line for call in calls for line in call.render.visible_text)


def assert_no_legacy_literal(calls: list[SlideCall]) -> None:
    text = all_text(calls)
    for pattern in LEGACY_TEXT:
        assert not pattern.search(text), pattern.pattern


# --------------------------------------------------------------------------- #
# Logo region measurement
# --------------------------------------------------------------------------- #


def dhash(image: Image.Image) -> int:
    """Difference hash of ``image`` (HASH_SIDE x HASH_SIDE bits)."""
    grey = image.convert("L").resize((HASH_SIDE + 1, HASH_SIDE), Image.Resampling.LANCZOS)
    pixels = grey.load()
    bits = 0
    for y in range(HASH_SIDE):
        for x in range(HASH_SIDE):
            bits = (bits << 1) | int(pixels[x, y] > pixels[x + 1, y])
    return bits


def distance(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def halo(box: tuple[int, int, int, int], size: tuple[int, int]) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = box
    return (max(0, x0 - LOGO_HALO), max(0, y0 - LOGO_HALO), min(size[0], x1 + LOGO_HALO), min(size[1], y1 + LOGO_HALO))


def logo_hash(image: Image.Image, box: tuple[int, int, int, int]) -> int:
    return dhash(image.crop(halo(box, image.size)))


def plate_drawn(render: SlideRender, box: tuple[int, int, int, int]) -> bool:
    raw = render.image.crop(box).convert("RGB").tobytes()
    white = sum(1 for i in range(0, len(raw), 3) if raw[i : i + 3] == b"\xff\xff\xff")
    return white >= PLATE_PIXELS


def plate_required(kit: BrandKit, render: SlideRender, box: tuple[int, int, int, int]) -> bool:
    """Req 27.6 and 27.13: the plate is drawn when the Logo's blue is under 3:1 on the mean background of the box."""
    mean = ImageStat.Stat(render.background_image.crop(box)).mean[:3]
    background = "#%02x%02x%02x" % tuple(round(value) for value in mean)
    return contrast_ratio(kit.logo_colors.blue, background) < 3.0


def kit_with_full_colour(kit: BrandKit, logo_path: Path) -> BrandKit:
    """``kit`` with its full-colour Logo file replaced by ``logo_path`` (everything else unchanged)."""
    logos = dict(kit.logos)
    logos["full_color"] = kit.logos["full_color"].model_copy(update={"prepared": str(logo_path)})
    return kit.model_copy(update={"logos": logos})


def render_with_logo(call: SlideCall, logo_path: Path) -> SlideRender:
    """The same slide, drawn by the same producer call, with ``logo_path`` as the full-colour Logo."""
    kit = kit_with_full_colour(call.style.kit, logo_path)
    style = dataclasses.replace(call.style, kit=kit)
    return _ORIGINAL_SLIDE(call.producer, style, call.script, call.section, call.entry, call.clip,
                           call.index, call.total)  # fmt: skip


def assert_slide_logo(call: SlideCall, box: tuple[int, int, int, int], expected: Path, other: Path, label: str) -> None:
    run_hash = logo_hash(call.render.image, box)
    expected_hash = logo_hash(render_with_logo(call, expected).image, box)
    other_hash = logo_hash(render_with_logo(call, other).image, box)
    assert distance(run_hash, expected_hash) <= MATCH_MAX_DISTANCE, f"{label}: logo differs from the expected Logo"
    assert distance(run_hash, other_hash) >= MISMATCH_MIN_DISTANCE, f"{label}: logo matches the other candidate"


def thumbnail(kit: BrandKit, theme: SubjectTheme) -> RenderedThumbnail:
    size = FORMATS["16x9"]
    background = Image.new("RGB", size, ImageColor.getrgb(theme.background))
    return compose_thumbnail(background, size, title="Introduction to Docker", badge="Season 1 · Lesson 1",
                             theme=theme, kit=kit)  # fmt: skip

def thumbnail_logo_box(image: Image.Image, logo_path: Path) -> tuple[int, int, int, int]:
    width, height = image.size
    margin = round(min(width, height) * 0.075)
    logo_height = round(height * 0.1)

    with Image.open(logo_path) as source:
        source_width, source_height = source.size

    scale = min(
        logo_height / max(1, source_height),
        (width * 0.3) / max(1, source_width),
    )
    logo_width = max(1, round(source_width * scale))
    rendered_height = max(1, round(source_height * scale))

    return (
        width - margin - logo_width,
        margin,
        width - margin,
        margin + rendered_height,
    )


def assert_renders_use_logo(calls: list[SlideCall], kit: BrandKit, expected: Path, other: Path) -> None:
    """Title card, outro and thumbnail draw ``expected`` as their full-colour Logo, with the plate rule."""
    title = only(calls, "title_card")
    outro = only(calls, "outro")

    assert_slide_logo(title, TITLE_LOGO_BOX, expected, other, "title card")
    assert_slide_logo(outro, OUTRO_LOGO_BOX, expected, other, "outro")
    assert plate_drawn(title.render, TITLE_LOGO_BOX) == plate_required(kit, title.render, TITLE_LOGO_BOX)
    assert plate_drawn(outro.render, OUTRO_LOGO_BOX) == plate_required(kit, outro.render, OUTRO_LOGO_BOX)

    theme = kit.subject_themes["technology"]
    run_thumb = thumbnail(kit, theme)
    assert run_thumb.logo_variant == "full_color"

    expected_thumb = thumbnail(kit_with_full_colour(kit, expected), theme)
    other_thumb = thumbnail(kit_with_full_colour(kit, other), theme)

    run_box = thumbnail_logo_box(
        run_thumb.image,
        kit.resolve(kit.logos["full_color"].prepared),
    )
    expected_box = thumbnail_logo_box(expected_thumb.image, expected)
    other_box = thumbnail_logo_box(other_thumb.image, other)

    run_hash = dhash(run_thumb.image.crop(run_box))
    expected_hash = dhash(expected_thumb.image.crop(expected_box))
    other_hash = dhash(other_thumb.image.crop(other_box))

    assert distance(run_hash, expected_hash) <= MATCH_MAX_DISTANCE, "thumbnail logo"
    assert distance(run_hash, other_hash) >= MISMATCH_MIN_DISTANCE, "thumbnail logo"


def snapshot_logo_file(storage: LocalFileStorage, snapshot: dict[str, Any]) -> Path:
    """The full-colour Logo file that a captured snapshot copied into run storage."""
    return storage.root.joinpath(*snapshot["logo"]["variants"]["full_color"]["file"].split("/"))


def candidate_file(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / "candidates" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# --------------------------------------------------------------------------- #
# Req 33.8: the four render runs
# --------------------------------------------------------------------------- #


def test_run_started_after_admin_change_renders_org_name_and_logo(
    default_kit: tuple[DefaultBranding, BrandKit], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Req 33.8, run 1: an Admin changes Product_Name and Logo, then a new run starts. The renders show the new values only."""
    default, base = default_kit
    storage = LocalFileStorage(tmp_path / "storage")
    store = InMemoryBrandingStore()
    write_org(store, storage, {"product_name": ORG_NAME, "tagline": ORG_TAGLINE}, images={"logo": ORG_LOGO})

    snapshot = capture(RUN_ID, store, storage, default)
    run = GenerationRun(program_name="Docker", phase="execute", render_branding_snapshot=snapshot)
    kit = kit_for_run(run, base, storage_root=storage.root)
    calls = render_lesson(storage, kit, monkeypatch)

    assert_no_legacy_literal(calls)
    assert ORG_NAME in only(calls, "outro").render.visible_text
    assert ORG_TAGLINE in only(calls, "outro").render.visible_text
    assert DEFAULT_NAME not in all_text(calls)
    assert DEFAULT_TAGLINE not in all_text(calls)
    other = candidate_file(tmp_path, "default_logo.png", default.image_path("logo").read_bytes())
    assert_renders_use_logo(calls, kit, expected=snapshot_logo_file(storage, snapshot), other=other)


def test_run_started_before_change_keeps_its_snapshot_when_resumed(
    default_kit: tuple[DefaultBranding, BrandKit], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Req 33.8, run 2: the run starts under Default_Branding, the Admin changes the branding, and the run resumes."""
    default, base = default_kit
    storage = LocalFileStorage(tmp_path / "storage")
    store = InMemoryBrandingStore()
    snapshot = capture(RUN_ID, store, storage, default)
    run = GenerationRun(program_name="Docker", phase="execute", render_branding_snapshot=snapshot)

    write_org(store, storage, {"product_name": ORG_NAME, "tagline": ORG_TAGLINE}, images={"logo": ORG_LOGO})
    assert stored_org(store).values["product_name"] == ORG_NAME  # the change is in place before the resume

    kit = kit_for_run(run, base, storage_root=storage.root)
    calls = render_lesson(storage, kit, monkeypatch)

    assert_no_legacy_literal(calls)
    assert DEFAULT_NAME in only(calls, "outro").render.visible_text
    assert DEFAULT_TAGLINE in only(calls, "outro").render.visible_text
    assert ORG_NAME not in all_text(calls)
    other = candidate_file(tmp_path, "org_logo.png", ORG_LOGO)
    assert_renders_use_logo(calls, kit, expected=snapshot_logo_file(storage, snapshot), other=other)


def test_run_started_by_user_with_override_renders_org_values(
    default_kit: tuple[DefaultBranding, BrandKit], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Req 33.8, run 3: the user's override sets another Product_Name and Logo. The run renders the Org values."""
    default, base = default_kit
    storage = LocalFileStorage(tmp_path / "storage")
    store = InMemoryBrandingStore()
    write_org(store, storage, {"product_name": ORG_NAME, "tagline": ORG_TAGLINE}, images={"logo": ORG_LOGO})
    write_override(
        store, storage, OWNER_ID,
        {"product_name": OVERRIDE_NAME, "tagline": OVERRIDE_TAGLINE}, images={"logo": USER_LOGO},
    )  # fmt: skip

    snapshot = capture(RUN_ID, store, storage, default)
    org_logo = stored_image_bytes(store, storage, stored_org(store).values, "logo")
    assert storage.read_bytes(snapshot["logo"]["variants"]["full_color"]["file"]) == org_logo
    run = GenerationRun(program_name="Docker", phase="execute", render_branding_snapshot=snapshot)
    kit = kit_for_run(run, base, storage_root=storage.root)
    calls = render_lesson(storage, kit, monkeypatch)

    assert_no_legacy_literal(calls)
    assert ORG_NAME in only(calls, "outro").render.visible_text
    assert ORG_TAGLINE in only(calls, "outro").render.visible_text
    assert OVERRIDE_NAME not in all_text(calls)
    assert OVERRIDE_TAGLINE not in all_text(calls)
    other = candidate_file(tmp_path, "user_logo.png", USER_LOGO)
    assert_renders_use_logo(calls, kit, expected=snapshot_logo_file(storage, snapshot), other=other)


def test_run_under_default_branding_draws_brand_kit_full_colour_logo(
    default_kit: tuple[DefaultBranding, BrandKit], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Req 33.8, run 4: a run under Default_Branding draws the Brand_Kit full_color Logo, with the plate rule applied."""
    default, base = default_kit
    storage = LocalFileStorage(tmp_path / "storage")
    run = GenerationRun(program_name="Docker", phase="execute")  # a run without a snapshot: Default_Branding
    kit = kit_for_run(run, base, storage_root=storage.root)

    brand_kit_logo = base.root / "assets" / "brand" / "logo_full_color.png"
    assert Path(kit.logos["full_color"].prepared) == brand_kit_logo
    # The Default_Branding logo is an animated GIF: the kit's full-colour PNG holds its first frame.
    kit_logo_pixels = Image.open(brand_kit_logo).convert("RGBA").tobytes()
    assert kit_logo_pixels == first_frame(default.image_path("logo").read_bytes()).tobytes()
    calls = render_lesson(storage, kit, monkeypatch)

    assert_no_legacy_literal(calls)
    assert DEFAULT_NAME in only(calls, "outro").render.visible_text
    assert DEFAULT_TAGLINE in only(calls, "outro").render.visible_text
    # The fixture Logo is under 3:1 on the slide background, so the plate is drawn (Req 27.13).
    assert plate_required(kit, only(calls, "title_card").render, TITLE_LOGO_BOX)
    other = candidate_file(tmp_path, "org_logo.png", ORG_LOGO)
    assert_renders_use_logo(calls, kit, expected=brand_kit_logo, other=other)


# --------------------------------------------------------------------------- #
# Examples: fallbacks and the run font set
# --------------------------------------------------------------------------- #


def test_unreadable_org_logo_falls_back_to_default_with_qa_note(
    default_kit: tuple[DefaultBranding, BrandKit], tmp_path: Path
) -> None:
    """Req 27.11: an Org Logo that cannot be read is replaced by the Default Logo, with a note in the snapshot."""
    default, _ = default_kit
    storage = LocalFileStorage(tmp_path / "storage")
    store = InMemoryBrandingStore()
    write_org(store, storage, {"product_name": ORG_NAME}, images={"logo": ORG_LOGO})
    asset_id = stored_org(store).values["logo"]["asset_id"]
    record = asyncio.run(store.asset(asset_id))
    assert record is not None
    storage.root.joinpath(*record.storage_key.split("/")).write_bytes(b"not an image")

    snapshot = capture(RUN_ID, store, storage, default)

    assert snapshot["logo"]["source"] == "default"
    assert any("logo" in note for note in snapshot["notes"])
    assert storage.read_bytes(snapshot["logo"]["variants"]["full_color"]["file"]) == default.image_path("logo").read_bytes()
    assert snapshot["product_name"] == ORG_NAME  # the other Org values still apply


def test_pre_migration_run_renders_with_default_branding_kit_files(
    default_kit: tuple[DefaultBranding, BrandKit], tmp_path: Path
) -> None:
    """Req 32.4: a run created before migration 0012 has no snapshot and renders with the Brand_Kit files."""
    default, base = default_kit
    run = GenerationRun(program_name="Docker", phase="execute")

    kit = kit_for_run(run, base, storage_root=tmp_path)

    assert kit.name == default.value("product_name") == DEFAULT_NAME
    assert kit.tagline == default.value("tagline")
    assert Path(kit.logos["full_color"].prepared) == base.root / "assets" / "brand" / "logo_full_color.png"
    assert Path(kit.logos["full_color"].mark) == base.root / "assets" / "brand" / "logo_full_color_mark.png"
    assert default_render_snapshot(default, base_kit=base)["logo"]["location"] == "kit"


def test_font_set_uses_manifest_files_and_default_families_for_unusable_fonts() -> None:
    """Req 27.10 and 27.12: the run's fonts resolve to the files the dashboard serves; a system or missing family falls back."""
    served = fontset_for({"font_heading": "Manrope", "font_body": "DM Sans"})
    assert Path(served.heading).name == "Manrope-VariableFont.ttf"
    assert Path(served.body).name == "DMSans-VariableFont.ttf"
    assert Path(served.heading).parent == FONTS_DIR

    unusable = fontset_for({"font_heading": "Georgia", "font_body": "Arial"})
    assert Path(unusable.heading).name == "Manrope-VariableFont.ttf"
    assert Path(unusable.body).name == "DMSans-VariableFont.ttf"
    assert any("Georgia" in warning for warning in unusable.warnings)
    assert any("Arial" in warning for warning in unusable.warnings)
