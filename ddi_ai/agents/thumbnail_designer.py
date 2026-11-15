"""Thumbnail Designer sub-agent (task 20.2, Req 5.9, Req 14).

Per lesson (and once for the course cover):

1. **Concept.** The ``cheap`` LLM role writes a short visual concept for the
   background art from the lesson title / summary and the subject theme. No
   LLM, an LLM error or an exhausted cost cap -> a deterministic concept.
2. **Art.** :func:`ddi_ai.image.generator.build_image_prompt` adds the brand
   palette and the no-text / no-logo / no-faces constraints; the
   :class:`~ddi_ai.image.generator.ImageProvider` renders it (Replicate, or the
   branded placeholder). A failed generation falls back to the placeholder.
3. **Compose** with Pillow, for 1280x720 (16:9 promo) and 1080x1080 (social):
   cover-crop, dark theme-colored scrim behind the text, title (<= 6 words,
   wrapped, Fraunces from ``assets/fonts`` if present), season / lesson badge,
   and the full-colour Logo (``pick_full_logo``, on a plate below 3:1). The
   title's contrast against its local background is measured (WCAG 2.1, 4.5:1)
   and the scrim is strengthened until it passes.
4. **Save** ``courses/<slug>/thumbnails/<id>-16x9.png`` and ``<id>-1x1.png``
   (``cover-16x9.png`` / ``cover-1x1.png`` for the course) plus
   ``manifest.json`` with alt text, contrast and provenance.

A course batch runs with bounded concurrency and a cost cap
(``image.max_cost_usd``); once the cap would be passed, the remaining items use
the placeholder renderer.

CLI::

    python -m ddi_ai.agents.thumbnail_designer --slug docker [--lesson s01e01] [--placeholder]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps, ImageStat
from pydantic import BaseModel, ConfigDict, Field

from ddi_ai.agents.base import SubAgent
from ddi_ai.brand.kit import (
    AA_TEXT,
    REPO_ROOT,
    BrandKit,
    SubjectTheme,
    contrast_ratio,
    load_brand_kit,
    pick_full_logo,
    text_color_for,
    theme_for,
)
from ddi_ai.cache.reuse import fingerprint, route_model
from ddi_ai.image.generator import (
    BrandedPlaceholderProvider,
    ImageGenerationError,
    ImageProvider,
    ImageRequest,
    build_image_prompt,
    png_bytes,
    seed_for,
    theme_palette,
)
from ddi_ai.llm.client import LLMClient
from ddi_ai.llm.errors import LLMAccountError, LLMError
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

THUMBS_DIR = "thumbnails"
MANIFEST_NAME = "manifest.json"
COVER_ID = "cover"
FORMATS: dict[str, tuple[int, int]] = {"16x9": (1280, 720), "1x1": (1080, 1080)}
MAX_TITLE_WORDS = 6  # Req 14.4
MAX_TITLE_LINES = 3
OVERLAY_STEPS: tuple[float, ...] = (0.55, 0.65, 0.75, 0.85, 0.95, 1.0)
FONTS_DIR = REPO_ROOT / "assets" / "fonts"
_LESSON_ID = re.compile(r"^s(\d{2})e(\d{2})$")
_STOPWORDS = frozenset(
    "a an and the of to in on for with from by your you how what why is are into at as or vs".split()
)


class ThumbnailDesignerError(Exception):
    """The course or lesson could not be found / loaded."""


# --------------------------------------------------------------------- models


class VisualConcept(BaseModel):
    """LLM output: the background-art concept for one thumbnail."""

    model_config = ConfigDict(extra="ignore")

    concept: str = Field(min_length=1, max_length=400)
    motifs: list[str] = Field(default_factory=list, max_length=5)


class ThumbnailResult(BaseModel):
    id: str
    title: str
    badge: str
    keys: dict[str, str]  # format -> storage key ("" when not saved)
    alt_text: str
    concept: str
    concept_source: str  # "llm" | "fallback"
    provider: str
    model: str
    seed: int
    cost_usd: float = 0.0
    text_color: str
    contrast: dict[str, float]  # format -> worst-case title contrast
    overlay: dict[str, float]  # format -> scrim strength used
    logo: dict[str, str]  # format -> logo variant ("" when no logo file)
    passes_contrast: bool
    warnings: list[str] = Field(default_factory=list)
    # Inputs (title, summary, theme, provider, prompt); "" when a fallback was forced
    # (cost cap, failed generation / concept) so the item is retried next run.
    fingerprint: str = ""


class ThumbnailBatch(BaseModel):
    course_slug: str
    theme: str
    palette: list[str]
    items: list[ThumbnailResult]
    cost_usd: float
    max_cost_usd: float
    warnings: list[str] = Field(default_factory=list)
    manifest_key: str | None = None
    reused: int = 0  # items whose saved thumbnails had the same fingerprint (not redrawn)


@dataclass(frozen=True)
class ThumbnailItem:
    """One thing to draw: a lesson or the course cover."""

    id: str
    title: str  # display title, <= 6 words
    full_title: str
    badge: str
    summary: str | None = None

    @classmethod
    def for_lesson(cls, lesson_id: str, title: str, summary: str | None = None,
                   short_title: str | None = None) -> ThumbnailItem:
        return cls(lesson_id, display_title(short_title or title), title, badge_text(lesson_id), summary)

    @classmethod
    def for_cover(cls, title: str, total_seasons: int | None = None, summary: str | None = None) -> ThumbnailItem:
        badge = f"{total_seasons} Seasons" if total_seasons else "Course"
        return cls(COVER_ID, display_title(title), title, badge, summary)


# ------------------------------------------------------------------- helpers


def display_title(title: str, max_words: int = MAX_TITLE_WORDS) -> str:
    """At most ``max_words`` words (Req 14.4), trailing punctuation removed."""
    words = " ".join(title.split()).split(" ")
    out = " ".join(words[:max_words]).strip()
    return out.rstrip(" :;,.-") or title.strip()


def badge_text(lesson_id: str) -> str:
    m = _LESSON_ID.match(lesson_id)
    if not m:
        return lesson_id
    return f"Season {int(m.group(1))} · Lesson {int(m.group(2))}"


def fallback_concept(title: str, summary: str | None, theme: SubjectTheme) -> VisualConcept:
    """Deterministic concept from the title words and the theme."""
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9+#-]*", f"{title} {summary or ''}")
             if w.lower() not in _STOPWORDS]
    keywords = list(dict.fromkeys(w.lower() for w in words))[:4]
    subject = (theme.label or theme.name or "course").split("(")[0].strip().lower()
    idea = ", ".join(keywords) if keywords else "learning and discovery"
    concept = (
        f"Abstract {subject} composition of layered geometric forms and soft light suggesting {idea}"
    )
    return VisualConcept(concept=concept[:400], motifs=keywords)


def alt_text(item: ThumbnailItem, kit: BrandKit) -> str:
    return f"{kit.name} thumbnail, {item.badge}: {item.full_title}"


def find_font_file(family: str, fonts_dir: Path | None = None) -> Path | None:
    """``assets/fonts/<Family>*.ttf|otf``, preferring bold / semibold / variable files."""
    root = fonts_dir or FONTS_DIR
    if not root.is_dir():
        return None
    files = sorted(p for p in root.glob(f"{family}*") if p.suffix.lower() in (".ttf", ".otf"))
    if not files:
        return None
    for marker in ("SemiBold", "Bold", "Variable", "Regular"):
        for p in files:
            if marker in p.name and "Italic" not in p.name:
                return p
    upright = [p for p in files if "Italic" not in p.name]
    return (upright or files)[0]


def load_font(size: int, family: str = "Fraunces", fonts_dir: Path | None = None) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    path = find_font_file(family, fonts_dir)
    if path is not None:
        try:
            return ImageFont.truetype(str(path), size)
        except OSError:
            logger.warning("could not load font %s; using the default font", path.name)
    return ImageFont.load_default(size=size)


def wrap_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: float) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if current and draw.textlength(trial, font=font) > max_width:
            lines.append(current)
            current = word
        else:
            current = trial
    if current:
        lines.append(current)
    return lines


def _hex(rgb: Sequence[float]) -> str:
    return "#" + "".join(f"{max(0, min(255, round(c))):02x}" for c in rgb[:3])


def measure_contrast(img: Image.Image, box: tuple[int, int, int, int], text_hex: str) -> tuple[float, str]:
    """Worst-case WCAG contrast of ``text_hex`` over the region (downsampled 6x to local averages)."""
    region = img.crop(box).convert("RGB")
    w, h = region.size
    region = region.resize((max(1, w // 6), max(1, h // 6)), Image.Resampling.BOX)
    worst, worst_hex = 99.0, text_hex
    seen: set[tuple[int, int, int]] = set()
    for px in region.getdata():
        if px in seen:
            continue
        seen.add(px)
        hx = _hex(px)
        ratio = contrast_ratio(text_hex, hx)
        if ratio < worst:
            worst, worst_hex = ratio, hx
    return worst, worst_hex


def average_hex(img: Image.Image, box: tuple[int, int, int, int]) -> str:
    return _hex(ImageStat.Stat(img.crop(box).convert("RGB")).mean)


# -------------------------------------------------------------------- compose


@dataclass
class _Layout:
    margin: int
    title_font: Any
    title_size: int
    lines: list[str]
    line_h: int
    title_box: tuple[int, int, int, int]
    badge_font: Any
    badge_box: tuple[int, int, int, int]
    region_top: int
    text_right: int


@dataclass
class RenderedThumbnail:
    image: Image.Image
    contrast: float
    local_background: str
    text_color: str
    overlay_strength: float
    logo_variant: str
    passes: bool
    warnings: list[str] = field(default_factory=list)


def _layout(size: tuple[int, int], title: str, badge: str, fonts_dir: Path | None) -> _Layout:
    w, h = size
    margin = round(min(w, h) * 0.075)
    wide = w > h
    max_w = int(w * 0.62) if wide else w - 2 * margin
    draw = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    size_px = int(h * (0.115 if wide else 0.095))
    min_px = max(16, int(h * 0.05))
    while True:
        font = load_font(size_px, "Fraunces", fonts_dir)
        lines = wrap_text(draw, title, font, max_w)
        if (len(lines) <= MAX_TITLE_LINES and all(draw.textlength(x, font=font) <= max_w for x in lines)) \
                or size_px <= min_px:
            break
        size_px = max(min_px, size_px - 4)
    line_h = round(size_px * 1.18)
    block_h = line_h * len(lines)
    title_y0 = h - margin - block_h
    widest = max((draw.textlength(x, font=font) for x in lines), default=0)

    badge_px = max(16, int(h * (0.036 if wide else 0.03)))
    badge_font = load_font(badge_px, "Inter", fonts_dir)
    tb = draw.textbbox((0, 0), badge, font=badge_font)
    pad_x, pad_y = round(badge_px * 0.7), round(badge_px * 0.45)
    bw, bh = (tb[2] - tb[0]) + 2 * pad_x, (tb[3] - tb[1]) + 2 * pad_y
    gap = round(h * 0.03)
    badge_y0 = title_y0 - gap - bh
    pad = round(margin * 0.4)
    text_right = min(w, int(margin + max(widest, bw) + pad))
    title_box = (max(0, margin - pad), max(0, title_y0 - pad // 2), text_right, min(h, h - margin + pad))
    return _Layout(margin, font, size_px, lines, line_h, title_box, badge_font,
                   (margin, badge_y0, margin + bw, badge_y0 + bh), max(0, badge_y0 - pad), text_right)


def _scrim(size: tuple[int, int], layout: _Layout, strength: float, fade_right: bool) -> Image.Image:
    """Alpha mask: uniform ``strength`` over the text region, ramping to 0 above it."""
    w, h = size
    a = round(255 * strength)
    ramp = max(1, int(h * 0.25))
    top = layout.region_top
    start = max(0, top - ramp)
    col = [0 if y < start else a if y >= top else round(a * (y - start) / max(1, top - start)) for y in range(h)]
    mask = Image.new("L", (1, h))
    mask.putdata(col)
    mask = mask.resize((w, h), Image.Resampling.NEAREST)
    if fade_right:
        x0 = layout.text_right
        row = [255 if x <= x0 else round(255 - 150 * (x - x0) / max(1, w - x0)) for x in range(w)]
        hm = Image.new("L", (w, 1))
        hm.putdata(row)
        mask = ImageChops.multiply(mask, hm.resize((w, h), Image.Resampling.NEAREST))
    return mask


def _paste_logo(img: Image.Image, kit: BrandKit, margin: int) -> tuple[str, list[str]]:
    """Paste the full-colour Logo top-right; a light plate when it has under 3:1 (Req 27.13, 27.6)."""
    w, h = img.size
    logo_h = round(h * (0.1 if w > h else 0.075))
    region = (max(0, w - margin - logo_h * 3), margin, w - margin, margin + logo_h)
    variant = pick_full_logo(kit, average_hex(img, region))
    path = kit.resolve(variant.prepared)
    if not path.is_file():
        return "", [f"logo file missing: {variant.prepared}"]
    with Image.open(path) as src:
        logo = src.convert("RGBA")
    scale = min(logo_h / max(1, logo.height), (w * 0.3) / max(1, logo.width))
    lw, lh = max(1, round(logo.width * scale)), max(1, round(logo.height * scale))
    logo = logo.resize((lw, lh), Image.Resampling.LANCZOS)
    x, y = w - margin - lw, margin
    if variant.needs_plate:
        pad = round(lh * 0.25)
        ImageDraw.Draw(img).rounded_rectangle((x - pad, y - pad, x + lw + pad, y + lh + pad),
                                              radius=pad, fill=kit.colors.text_on_dark)
    img.paste(logo, (x, y), logo)
    return variant.name, []


def compose_thumbnail(
    background: Image.Image,
    size: tuple[int, int],
    *,
    title: str,
    badge: str,
    theme: SubjectTheme,
    kit: BrandKit,
    fonts_dir: Path | None = None,
    overlay_steps: Sequence[float] = OVERLAY_STEPS,
) -> RenderedThumbnail:
    """Crop the art to ``size`` and add scrim, badge, title and logo (contrast-checked)."""
    w, h = size
    art = ImageOps.fit(background.convert("RGB"), size, Image.Resampling.LANCZOS)
    layout = _layout(size, title, badge, fonts_dir)
    text = text_color_for(theme.background_dark, kit)
    scrim_color = Image.new("RGB", size, theme.background_dark)

    img = art
    ratio, local = 1.0, theme.background_dark
    strength = overlay_steps[-1]
    for strength in overlay_steps:
        img = Image.composite(scrim_color, art, _scrim(size, layout, strength, fade_right=w > h))
        ratio, local = measure_contrast(img, layout.title_box, text.color)
        if ratio >= AA_TEXT:
            break
    warnings: list[str] = []
    passes = ratio >= AA_TEXT
    if not passes:
        warnings.append(f"title contrast {ratio:.2f}:1 is below {AA_TEXT}:1 at full overlay")

    draw = ImageDraw.Draw(img)
    # Badge: accent pill when its text reaches AA on the accent, else a dark pill with an accent outline.
    badge_choice = text_color_for(theme.accent, kit)
    if badge_choice.meets_aa:
        fill, outline, badge_fg = theme.accent, None, badge_choice.color
    else:
        fill, outline, badge_fg = theme.background_dark, theme.accent, text.color
    bx0, by0, bx1, by1 = layout.badge_box
    draw.rounded_rectangle(layout.badge_box, radius=(by1 - by0) // 2, fill=fill, outline=outline,
                           width=2 if outline else 0)
    draw.text(((bx0 + bx1) / 2, (by0 + by1) / 2), badge, font=layout.badge_font, fill=badge_fg, anchor="mm")

    y = h - layout.margin - layout.line_h * len(layout.lines)
    for line in layout.lines:
        draw.text((layout.margin, y), line, font=layout.title_font, fill=text.color)
        y += layout.line_h

    logo_variant, logo_warnings = _paste_logo(img, kit, layout.margin)
    warnings += logo_warnings
    return RenderedThumbnail(img, ratio, local, text.color, strength, logo_variant, passes, warnings)


# ---------------------------------------------------------------------- agent


def thumbnails_prefix(slug: str) -> str:
    return f"courses/{slug}/{THUMBS_DIR}"


def thumbnail_key(slug: str, item_id: str, fmt: str) -> str:
    return f"{thumbnails_prefix(slug)}/{item_id}-{fmt}.png"


class ThumbnailDesigner(SubAgent):
    name = "thumbnail_designer"
    role = "cheap"

    def __init__(
        self,
        provider: ImageProvider,
        storage: FileStorage | None = None,
        *,
        llm: LLMClient | None = None,
        kit: BrandKit | None = None,
        fallback_provider: ImageProvider | None = None,
        max_cost_usd: float = 2.0,
        concurrency: int = 3,
        fonts_dir: Path | None = None,
        prompt_version: str = "v1",
    ) -> None:
        super().__init__(llm, prompt_version=prompt_version)  # type: ignore[arg-type]
        self.provider = provider
        self.fallback = fallback_provider or BrandedPlaceholderProvider()
        self.storage = storage
        self.kit = kit or load_brand_kit()
        self.max_cost_usd = max_cost_usd
        self.concurrency = max(1, concurrency)
        self.fonts_dir = fonts_dir
        self._spent = 0.0
        self._lock = asyncio.Lock()

    @property
    def spent_usd(self) -> float:
        return round(self._spent, 6)

    async def _reserve(self, amount: float) -> bool:
        async with self._lock:
            if self._spent + amount > self.max_cost_usd + 1e-9:
                return False
            self._spent += amount
            return True

    async def _settle(self, reserved: float, actual: float) -> None:
        async with self._lock:
            self._spent += actual - reserved

    async def concept_for(self, item: ThumbnailItem, course_title: str, theme: SubjectTheme) -> tuple[VisualConcept, str, list[str]]:
        fallback = fallback_concept(item.full_title, item.summary, theme)
        if self.llm is None:
            return fallback, "fallback", []
        if self._spent >= self.max_cost_usd:
            return fallback, "fallback", ["cost cap reached; deterministic concept used"]
        messages = self.new_conversation() + [{
            "role": "user",
            "content": self.prompt(
                "concept",
                course_title=course_title,
                theme=theme.label or theme.name,
                lesson_id=item.id,
                lesson_title=item.full_title,
                summary=(item.summary or "(none)")[:800],
            ),
        }]
        try:
            concept, response = await self.llm.complete_json(messages, VisualConcept, self.role)
        except LLMAccountError:
            raise  # no credit / bad key: fatal for the run, not a fallback case
        except LLMError as exc:
            logger.warning("concept for %s: LLM failed (%s); using fallback", item.id, type(exc).__name__)
            return fallback, "fallback", [f"LLM concept failed ({type(exc).__name__}); deterministic concept used"]
        await self._settle(0.0, float(response.cost_usd))
        return concept, "llm", []

    def fingerprint(self, slug: str, item: ThumbnailItem, theme: SubjectTheme, course_title: str = "") -> str:
        """What the thumbnail is drawn from: item text, theme / palette, provider, concept prompt."""
        return fingerprint(
            "thumbnail",
            {
                "slug": slug,
                "item": [item.id, item.title, item.full_title, item.badge, item.summary],
                "course_title": course_title,
                "theme": theme.name,
                "palette": list(theme_palette(theme, self.kit)),
                "formats": {k: list(v) for k, v in FORMATS.items()},
                "provider": [getattr(self.provider, "name", type(self.provider).__name__),
                             str(getattr(self.provider, "model", "") or "")],
                "llm": route_model(self.llm, self.role) if self.llm is not None else None,
                "prompt_version": self.prompt_version,
            },
        )

    async def design_item(self, slug: str, item: ThumbnailItem, theme: SubjectTheme, course_title: str = "",
                          *, fp: str = "") -> tuple[ThumbnailResult, dict[str, Image.Image]]:
        concept, source, warnings = await self.concept_for(item, course_title or item.full_title, theme)
        # A forced fallback (LLM concept failed, cost cap, failed generation) is not reusable.
        degraded = self.llm is not None and source == "fallback"
        prompt = build_image_prompt(concept.concept, theme, self.kit)
        seed = seed_for(f"{slug}/{item.id}")
        request = ImageRequest.from_prompt(prompt, seed)

        provider = self.provider
        est = float(getattr(provider, "cost_per_image_usd", 0.0))
        if est > 0 and not await self._reserve(est):
            warnings.append(f"cost cap ${self.max_cost_usd:.2f} reached; placeholder art used")
            provider, est = self.fallback, 0.0
            degraded = True
        try:
            art = await provider.generate(request)
            if est:
                await self._settle(est, art.cost_usd)
        except ImageGenerationError as exc:
            if est:
                await self._settle(est, 0.0)
            if provider is self.fallback:
                raise
            logger.warning("image for %s failed: %s; using placeholder", item.id, exc)
            warnings.append(f"image generation failed ({type(exc).__name__}); placeholder art used")
            art = await self.fallback.generate(request)
            degraded = True
        background = art.to_pil()

        images: dict[str, Image.Image] = {}
        contrast: dict[str, float] = {}
        overlay: dict[str, float] = {}
        logos: dict[str, str] = {}
        passes = True
        text_color = ""
        for fmt, size in FORMATS.items():
            rendered = compose_thumbnail(background, size, title=item.title, badge=item.badge, theme=theme,
                                         kit=self.kit, fonts_dir=self.fonts_dir)
            images[fmt] = rendered.image
            contrast[fmt] = rendered.contrast
            overlay[fmt] = rendered.overlay_strength
            logos[fmt] = rendered.logo_variant
            passes = passes and rendered.passes
            text_color = rendered.text_color
            warnings += [f"{fmt}: {w}" for w in rendered.warnings]

        keys = {fmt: "" for fmt in FORMATS}
        if self.storage is not None:
            for fmt, img in images.items():
                keys[fmt] = self.storage.save(thumbnail_key(slug, item.id, fmt), png_bytes(img))
        result = ThumbnailResult(
            id=item.id, title=item.title, badge=item.badge, keys=keys, alt_text=alt_text(item, self.kit),
            concept=concept.concept, concept_source=source, provider=art.provider, model=art.model, seed=seed,
            cost_usd=art.cost_usd, text_color=text_color, contrast=contrast, overlay=overlay, logo=logos,
            passes_contrast=passes, warnings=list(dict.fromkeys(warnings)),
            fingerprint="" if degraded or self.storage is None else fp,
        )
        return result, images

    def _previous(self, slug: str) -> dict[str, ThumbnailResult]:
        """Manifest entries by id (empty without storage / manifest)."""
        if self.storage is None:
            return {}
        key = f"{thumbnails_prefix(slug)}/{MANIFEST_NAME}"
        try:
            if not self.storage.exists(key):
                return {}
            data = json.loads(self.storage.read_bytes(key))
        except (OSError, ValueError):
            return {}
        out: dict[str, ThumbnailResult] = {}
        for raw in data.get("items") or [] if isinstance(data, dict) else []:
            try:
                entry = ThumbnailResult.model_validate(raw)
            except ValueError:
                continue
            out[entry.id] = entry
        return out

    def _reusable(self, previous: dict[str, ThumbnailResult], item: ThumbnailItem, fp: str) -> ThumbnailResult | None:
        old = previous.get(item.id)
        if old is None or not old.fingerprint or old.fingerprint != fp or self.storage is None:
            return None
        if not all(old.keys.get(fmt) and self.storage.exists(old.keys[fmt]) for fmt in FORMATS):
            return None
        return old

    async def design_items(self, slug: str, items: Sequence[ThumbnailItem], theme: SubjectTheme,
                           course_title: str = "", *, force: bool = False) -> ThumbnailBatch:
        """Render ``items`` with at most ``concurrency`` in flight; writes the manifest when storing.

        An item whose saved thumbnails were drawn from the same inputs (:meth:`fingerprint`,
        both PNGs still present) is reused as-is, unless ``force``.
        """
        sem = asyncio.Semaphore(self.concurrency)
        previous = {} if force else self._previous(slug)
        reused = 0

        async def one(item: ThumbnailItem) -> ThumbnailResult:
            nonlocal reused
            fp = self.fingerprint(slug, item, theme, course_title)
            if (old := self._reusable(previous, item, fp)) is not None:
                reused += 1
                logger.info("%s/%s: thumbnail inputs unchanged; reused", slug, item.id)
                return old
            async with sem:
                result, _ = await self.design_item(slug, item, theme, course_title, fp=fp)
                return result

        results = await asyncio.gather(*(one(i) for i in items))
        warnings = sorted({w for r in results for w in r.warnings})
        batch = ThumbnailBatch(
            course_slug=slug, theme=theme.name, palette=list(theme_palette(theme, self.kit)),
            items=list(results), cost_usd=self.spent_usd, max_cost_usd=self.max_cost_usd, warnings=warnings,
            reused=reused,
        )
        if self.storage is not None:
            key = f"{thumbnails_prefix(slug)}/{MANIFEST_NAME}"
            merged = self._merge_manifest(key, batch)
            batch.manifest_key = self.storage.save(key, json.dumps(merged, indent=2).encode("utf-8"))
        return batch

    def _merge_manifest(self, key: str, batch: ThumbnailBatch) -> dict[str, Any]:
        """Keep entries of items not in this batch (single-lesson reruns)."""
        data = batch.model_dump(mode="json")
        assert self.storage is not None
        if self.storage.exists(key):
            try:
                old = json.loads(self.storage.read_bytes(key))
                ids = {i["id"] for i in data["items"]}
                kept = [i for i in old.get("items", []) if isinstance(i, dict) and i.get("id") not in ids]
                data["items"] = sorted(kept + data["items"], key=lambda i: (i["id"] == COVER_ID, i["id"]))
            except (ValueError, KeyError, TypeError):
                logger.warning("ignoring unreadable %s", key)
        return data

    async def design_course(self, course: Any, *, lesson_ids: Sequence[str] | None = None,
                            include_cover: bool | None = None, domain: str | None = None,
                            force: bool = False) -> ThumbnailBatch:
        """Thumbnails for a :class:`~ddi_ai.models.course.Course` (all lessons + cover by default)."""
        theme = theme_for(self.kit, domain, course.program_name)
        lessons = list(course.lessons)
        if lesson_ids:
            wanted = set(lesson_ids)
            missing = wanted - {lesson.id for lesson in lessons}
            if missing:
                raise ThumbnailDesignerError(f"lesson(s) not in course {course.slug}: {', '.join(sorted(missing))}")
            lessons = [lesson for lesson in lessons if lesson.id in wanted]
        items = [ThumbnailItem.for_lesson(x.id, x.title, x.summary, x.short_title) for x in lessons]
        cover = (not lesson_ids) if include_cover is None else include_cover
        if cover:
            items.append(ThumbnailItem.for_cover(course.title, course.total_seasons, None))
        return await self.design_items(course.slug, items, theme, course.title, force=force)


# ------------------------------------------------------------------------ CLI


def load_course(storage: FileStorage, slug: str) -> Any:
    from ddi_ai.models.course import Course
    from ddi_ai.spec.documents import spec_prefix

    key = f"{spec_prefix(slug)}/course.json"
    if not storage.exists(key):
        raise ThumbnailDesignerError(
            f"{key} not found; plan the course first "
            "(python -m ddi_ai.orchestrator.agent --program ... --mode plan-only)"
        )
    return Course.from_json(storage.read_bytes(key))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate branded lesson thumbnails (16:9 and 1:1).")
    parser.add_argument("--slug", required=True, help="course slug (courses/<slug>/spec/course.json)")
    parser.add_argument("--lesson", action="append", default=[], help="lesson id, e.g. s01e01 (repeatable)")
    parser.add_argument("--placeholder", action="store_true", help="branded placeholder art; no image API")
    parser.add_argument("--no-llm", action="store_true", help="deterministic concepts; no LLM call")
    parser.add_argument("--model", default=None, help="image model key (flux-schnell, sdxl) or Replicate id")
    parser.add_argument("--domain", default=None, help="subject theme / research domain override")
    parser.add_argument("--profile", choices=["dev", "test", "prod"], default=None)
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    from ddi_ai.config.loader import load_config
    from ddi_ai.image.generator import get_image_provider
    from ddi_ai.storage.files import get_storage

    try:
        config = load_config(args.profile)
        storage = get_storage()
        course = load_course(storage, args.slug)
        provider = get_image_provider(config, placeholder=args.placeholder, model=args.model)
        llm = None if args.no_llm else LLMClient(config)
        designer = ThumbnailDesigner(
            provider, storage, llm=llm, max_cost_usd=config.image.max_cost_usd,
            concurrency=config.image.concurrency,
        )
        batch = asyncio.run(designer.design_course(course, lesson_ids=args.lesson or None, domain=args.domain))
    except (ThumbnailDesignerError, ImageGenerationError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{len(batch.items)} thumbnail set(s) for {batch.course_slug} (theme {batch.theme}):")
    for r in batch.items:
        ratios = ", ".join(f"{k} {v:.1f}:1" for k, v in r.contrast.items())
        print(f"  {r.id:<8} {r.provider:<11} concept={r.concept_source:<8} contrast {ratios}")
        for key in r.keys.values():
            if key:
                print(f"           {key}")
    print(f"Cost: ${batch.cost_usd:.4f} (cap ${batch.max_cost_usd:.2f})")
    if batch.warnings:
        print("Warnings:")
        for w in batch.warnings:
            print(f"  - {w}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "COVER_ID",
    "FORMATS",
    "RenderedThumbnail",
    "ThumbnailBatch",
    "ThumbnailDesigner",
    "ThumbnailDesignerError",
    "ThumbnailItem",
    "ThumbnailResult",
    "VisualConcept",
    "alt_text",
    "badge_text",
    "compose_thumbnail",
    "display_title",
    "fallback_concept",
    "load_course",
    "measure_contrast",
    "thumbnail_key",
    "thumbnails_prefix",
]
