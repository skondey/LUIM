"""LUIM brand kit: models, loader, subject themes, contrast helpers.

The kit is a fixed identity (name, logo, fonts, navy/gold anchors) plus a
per-course *subject theme* (accent colors and backgrounds) chosen from the
course domain or program name. Logo variants are picked by background contrast
so the logo is never invisible (Req 13.4, Req 14.3, Req 22).

Pure Python: no Pillow needed here (only ``prepare_logos`` uses it).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

# Neither research_models nor the shared contrast module imports ddi_ai.brand, so neither is circular.
from ddi_ai.agents.research_models import DOMAINS as RESEARCH_DOMAINS
from ddi_ai.branding import contrast as _contrast

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_KIT_PATH = REPO_ROOT / "discovery" / "brand_kit.json"

DEFAULT_THEME = "default"
LOGO_VARIANTS = ("full_color", "black", "white")
UNAVAILABLE_STATUSES = frozenset({"unusable", "missing", "error"})

# WCAG 2.1 thresholds.
AA_TEXT = 4.5  # normal text (SC 1.4.3)
AA_GRAPHICS = 3.0  # non-text contrast: logos, icons (SC 1.4.11)

_HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def _check_hex(value: str) -> str:
    if not isinstance(value, str) or not _HEX.match(value):
        raise ValueError(f"not a hex color: {value!r}")
    return value.lower()


class _Model(BaseModel):
    # Tolerate extra keys (notes, labels) so the JSON can evolve additively.
    model_config = ConfigDict(extra="ignore")


class BrandColors(_Model):
    primary: str
    accent: str
    background: str
    text: str
    text_on_dark: str

    @field_validator("*")
    @classmethod
    def check_hex(cls, v: str) -> str:
        return _check_hex(v)


class LogoColors(_Model):
    gold: str
    blue: str
    sampled: bool = False
    note: str | None = None

    @field_validator("gold", "blue")
    @classmethod
    def check_hex(cls, v: str) -> str:
        return _check_hex(v)


class FontSpec(_Model):
    family: str
    fallback: str
    source: str

    @property
    def css_stack(self) -> str:
        """CSS ``font-family`` value, e.g. ``"Fraunces", Georgia, serif``."""
        return f'"{self.family}", {self.fallback}'


class BrandFonts(_Model):
    headings: FontSpec
    body: FontSpec


class LogoVariant(_Model):
    name: str = ""
    source: str
    prepared: str
    mark: str | None = None
    use_on: Literal["light", "dark"]
    status: str = "unprepared"
    note: str | None = None
    # Pixel copy of an opaque Logo (Part G): scored with logo_colors.blue, like full_color.
    plated: bool = False
    # Set by pick_logo: draw the logo on a light rounded plate because no
    # variant reaches 3:1 against the background.
    needs_plate: bool = False
    contrast: float | None = None


class SubjectTheme(_Model):
    name: str = ""
    label: str | None = None
    accent: str
    accent_2: str
    background_dark: str
    background_light: str
    default_background: Literal["dark", "light"]
    logo_preference: list[Literal["full_color", "black", "white"]] = Field(
        default_factory=lambda: ["full_color", "black", "white"]
    )

    @field_validator("accent", "accent_2", "background_dark", "background_light")
    @classmethod
    def check_hex(cls, v: str) -> str:
        return _check_hex(v)

    @property
    def background(self) -> str:
        """The theme's default background color."""
        return self.background_dark if self.default_background == "dark" else self.background_light


class TextColorChoice(_Model):
    color: str
    ratio: float
    meets_aa: bool  # False = neither brand text color reaches 4.5:1 (flagged)


class BrandKit(_Model):
    schema_version: int
    name: str
    tagline: str
    website: str
    colors: BrandColors
    logo_colors: LogoColors
    fonts: BrandFonts
    logos: dict[str, LogoVariant]
    subject_themes: dict[str, SubjectTheme]
    provenance: str | None = None

    _root: Path = PrivateAttr(default=REPO_ROOT)

    def model_post_init(self, context: object, /) -> None:
        for key, logo in self.logos.items():
            logo.name = key
        for key, theme in self.subject_themes.items():
            theme.name = key
        if DEFAULT_THEME not in self.subject_themes:
            raise ValueError("brand kit must define a 'default' subject theme")

    @property
    def root(self) -> Path:
        return self._root

    def resolve(self, relative: str) -> Path:
        """Resolve a repo-relative path stored in the kit."""
        p = Path(relative)
        return p if p.is_absolute() else self._root / p

    def is_available(self, variant: str) -> bool:
        """True when the prepared logo file exists and is not marked unusable."""
        logo = self.logos.get(variant)
        if logo is None or logo.status in UNAVAILABLE_STATUSES:
            return False
        return self.resolve(logo.prepared).is_file()


def load_brand_kit(path: str | Path | None = None, root: str | Path | None = None) -> BrandKit:
    """Load ``discovery/brand_kit.json`` (or ``path``).

    ``root`` is the directory that the kit's relative logo paths resolve
    against; defaults to the repository root.
    """
    kit_path = Path(path) if path is not None else DEFAULT_KIT_PATH
    data = json.loads(kit_path.read_text(encoding="utf-8"))
    kit = BrandKit.model_validate(data)
    kit._root = Path(root) if root is not None else REPO_ROOT
    return kit


# --------------------------------------------------------------------------- #
# Subject theme selection
# --------------------------------------------------------------------------- #

# Single source of truth for the subject: the Researcher's research domain
# (``ddi_ai.agents.research_models.DOMAINS`` / ``domains.classify_program``).
# Each research domain maps to exactly one subject theme:
#   * software, cloud, data, security share the "technology" palette.
#   * finance uses "business" (no separate finance palette).
#   * education uses "humanities": teaching/pedagogy sits with the
#     scholarly, discussion-based subjects and there is no education palette.
#   * gemology uses "default": the kit's navy/gold identity already
#     suits gems and diamonds, so no extra palette is needed.
DOMAIN_TO_THEME: dict[str, str] = {
    "software": "technology",
    "cloud": "technology",
    "data": "technology",
    "security": "technology",
    "engineering": "engineering",
    "mathematics": "mathematics",
    "science": "science",
    "health": "health",
    "psychology": "psychology",
    "business": "business",
    "finance": "business",
    "law": "law",
    "humanities": "humanities",
    "language": "language",
    "arts": "arts",
    "education": "humanities",
    "trades": "trades",
    "gemology": DEFAULT_THEME,
    "other": "other",
}

_unmapped = set(RESEARCH_DOMAINS) - set(DOMAIN_TO_THEME)
if _unmapped:  # pragma: no cover - guards edits to research_models.Domain
    raise RuntimeError(f"DOMAIN_TO_THEME is missing research domains: {sorted(_unmapped)}")
del _unmapped

# Fallback keyword table: theme -> keywords/phrases (lowercase), used only when
# neither the domain nor ``classify_program`` identifies the subject. Matching
# is case-insensitive on whole words (an optional trailing "s" is allowed):
#   1. Keywords are matched in ``domain`` first, then ``program_name``.
#   2. A hit nested inside a longer hit is ignored ("engineering" inside
#      "civil engineering", "psychology" inside "clinical psychology").
#   3. The theme with the most remaining hits wins; ties go to the longest
#      keyword, then to the theme listed first below.
#   4. No match -> "default".
# "computer engineering" is deliberately an engineering keyword (as in
# domains.py), not a technology one.
THEME_KEYWORDS: dict[str, tuple[str, ...]] = {
    "technology": (
        "technology", "information technology", "technical", "software",
        "software engineering", "computer science",
        "programming", "coding", "cloud", "aws", "azure", "gcp", "devops",
        "docker", "kubernetes", "k8", "k8s", "jenkins", "terraform", "ansible",
        "linux", "unix", "windows server", "windows", "python", "javascript",
        "typescript", "java", "golang", "sql", "database", "database management",
        "web development", "networking", "cybersecurity", "cyber security",
        "information security", "network security", "system engineering",
        "systems engineering", "sysadmin", "ai", "machine learning",
        "data science", "data engineering",
    ),
    "engineering": (
        "engineering", "civil engineering", "computer engineering", "mechanical",
        "mechanical engineering",
        "structural", "structural engineering", "building", "building engineering",
        "construction", "electrical", "electrical engineering", "aerospace",
        "chemical engineering", "geotechnical", "surveying", "cad", "fluid mechanics",
    ),
    "science": (
        "science", "food science", "physics", "chemistry", "biology", "biochemistry",
        "microbiology", "genetics", "ecology", "geology", "astronomy",
        "environmental science", "nutrition", "botany", "zoology", "quantum mechanics",
    ),
    "mathematics": (
        "mathematics", "math", "maths", "algebra", "calculus", "geometry",
        "statistics", "probability", "trigonometry", "linear algebra",
        "discrete mathematics", "number theory",
    ),
    "health": (
        "health", "medicine", "medical", "nursing", "clinical", "clinical psychology",
        "pharmacy", "pharmacology", "anatomy", "physiology", "public health",
        "healthcare", "dentistry", "first aid", "physiotherapy",
    ),
    "psychology": (
        "psychology", "behavioral science", "behavioural science", "cognitive science",
        "counseling", "counselling", "neuroscience",
    ),
    "business": (
        "business", "management", "marketing", "finance", "financial", "accounting",
        "economics", "entrepreneurship", "sales", "leadership", "project management",
        "investing", "banking", "mba", "human resources",
    ),
    "law": (
        "law", "legal", "contract", "contract law", "tort", "criminal law",
        "constitutional law", "litigation", "jurisprudence", "paralegal",
        "compliance", "intellectual property",
    ),
    "humanities": (
        "humanities", "philosophy", "ethics", "history", "literature", "religion",
        "theology", "classics", "anthropology", "sociology",
    ),
    "language": (
        "language", "linguistics", "english", "spanish", "french", "german",
        "mandarin", "chinese", "arabic", "japanese", "grammar", "esl", "writing",
        "technical writing",
    ),
    "arts": (
        "art", "arts", "design", "graphic design", "music", "photography", "film",
        "painting", "drawing", "animation", "illustration", "theater", "theatre",
    ),
    "trades": (
        "trades", "skilled trades", "plumbing", "hvac", "welding", "carpentry",
        "electrician", "masonry", "automotive", "auto mechanic", "roofing", "machining",
    ),
}

_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    (theme, kw, re.compile(r"(?<![a-z0-9])" + re.escape(kw) + r"s?(?![a-z0-9])"))
    for theme, kws in THEME_KEYWORDS.items()
    for kw in kws
]


_THEME_ORDER = {theme: i for i, theme in enumerate(THEME_KEYWORDS)}

# Short domain labels that are too ambiguous to be keywords inside titles.
DOMAIN_ALIASES: dict[str, str] = {"it": "technology", "tech": "technology", "stem": "science"}


def match_theme_name(text: str | None) -> str | None:
    """Theme name best supported by keywords in ``text`` (None if no match)."""
    if not text:
        return None
    norm = " ".join(text.lower().split())
    hits = [
        (theme, kw, m.start(), m.end())
        for theme, kw, pattern in _PATTERNS
        for m in pattern.finditer(norm)
    ]
    # Drop hits nested inside a longer hit ("engineering" in "computer engineering").
    kept = [
        h for h in hits
        if not any(o is not h and o[2] <= h[2] and h[3] <= o[3] and (o[3] - o[2]) > (h[3] - h[2])
                   for o in hits)
    ]
    if not kept:
        return None
    scores: dict[str, tuple[int, int]] = {}  # theme -> (count, longest keyword)
    for theme, kw, _start, _end in kept:
        count, longest = scores.get(theme, (0, 0))
        scores[theme] = (count + 1, max(longest, len(kw)))
    # Most hits, then longest keyword, then table order.
    return min(scores, key=lambda t: (-scores[t][0], -scores[t][1], _THEME_ORDER[t]))


def theme_for(kit: BrandKit, domain: str | None, program_name: str | None = None) -> SubjectTheme:
    """Pick the subject theme for a course.

    Resolution order (deterministic):
      a. ``domain`` is a theme name or a DOMAIN_ALIASES key ("it") -> that theme.
      b. ``domain`` is a research domain ("data", "finance") -> DOMAIN_TO_THEME.
      c. Otherwise classify ``program_name`` with the Researcher's
         ``classify_program`` and map through DOMAIN_TO_THEME. If that gives
         "other", fall back to THEME_KEYWORDS on ``domain`` then
         ``program_name``; no match -> "default".
    """
    themes = kit.subject_themes
    key = domain.strip().lower() if domain else ""
    key = DOMAIN_ALIASES.get(key, key)
    if key in themes:
        return themes[key]
    if key in DOMAIN_TO_THEME:
        return themes.get(DOMAIN_TO_THEME[key], themes[DEFAULT_THEME])
    if program_name and program_name.strip():
        # Lazy: keeps importing the brand kit cheap; domains.py never imports brand.
        from ddi_ai.agents.domains import classify_program

        name = DOMAIN_TO_THEME.get(classify_program(program_name), "other")
        if name != "other":
            return themes.get(name, themes[DEFAULT_THEME])
    for text in (domain, program_name):
        name = match_theme_name(text)
        if name and name in themes:
            return themes[name]
    return themes[DEFAULT_THEME]


# --------------------------------------------------------------------------- #
# Contrast (WCAG 2.1)
# --------------------------------------------------------------------------- #


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = _check_hex(hex_color)[1:]
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def relative_luminance(hex_color: str) -> float:
    """WCAG 2.1 relative luminance of an sRGB color (shared ``ddi_ai.branding.contrast`` table)."""
    return _contrast.luminance(_rgb(hex_color))


def contrast_ratio(hex1: str, hex2: str) -> float:
    """WCAG contrast ratio in [1, 21], rounded down to 2 decimals.

    Delegates to ``ddi_ai.branding.contrast`` so the video pipeline, the Branding_Service and
    the Branding_Editor report the same value for the same pair (Req 22.9, decision k).
    """
    return _contrast.ratio_2dp(_contrast.ratio(_rgb(hex1), _rgb(hex2)))


def text_color_for(background_hex: str, kit: BrandKit | None = None) -> TextColorChoice:
    """Brand text color (dark text or text-on-dark) with the higher contrast.

    ``meets_aa`` is False when even the better one is below 4.5:1.
    """
    dark = kit.colors.text if kit else "#0f172a"
    light = kit.colors.text_on_dark if kit else "#ffffff"
    options = [(contrast_ratio(c, background_hex), c) for c in (dark, light)]
    ratio, color = max(options, key=lambda o: o[0])
    return TextColorChoice(color=color, ratio=ratio, meets_aa=ratio >= AA_TEXT)


def _logo_contrast(kit: BrandKit, variant: str, background_hex: str) -> float:
    """Contrast of the variant's representative color against the background.

    The full-color logo is judged by its blue ("DIAMOND" wordmark and tagline):
    if the blue disappears, so does the readable part of the logo. The gold
    is the brand's own accent (about 2.2:1 on white by design; WCAG 1.4.11
    exempts logotypes), so it is not used as the gate. A ``plated`` variant
    (pixel copy of an opaque Logo) has the same pixels as full-color, so it is
    judged by the same blue.
    """
    logo = kit.logos.get(variant)
    if logo is not None and logo.plated:
        color = kit.logo_colors.blue
    elif variant == "white":
        color = kit.colors.text_on_dark
    elif variant == "black":
        color = "#000000"
    else:
        color = kit.logo_colors.blue
    return contrast_ratio(color, background_hex)


def pick_logo(
    kit: BrandKit, background_hex: str, theme: SubjectTheme | None = None
) -> LogoVariant:
    """Choose a logo variant for ``background_hex``.

    1. Walk the theme's ``logo_preference`` (default theme if None) and return
       the first available variant with >= 3:1 contrast (WCAG non-text).
    2. Else return the available variant with the best contrast if it passes.
    3. Else return the full-color logo with ``needs_plate=True`` (draw on a
       light rounded plate) instead of an invisible logo.
    Variants whose prepared file is missing or marked unusable are skipped.
    """
    theme = theme or kit.subject_themes[DEFAULT_THEME]
    order = list(dict.fromkeys([*theme.logo_preference, *LOGO_VARIANTS]))
    available = [v for v in order if v in kit.logos and kit.is_available(v)]
    scored = [(v, _logo_contrast(kit, v, background_hex)) for v in available]

    for variant, ratio in scored:
        if ratio >= AA_GRAPHICS:
            return kit.logos[variant].model_copy(update={"contrast": ratio, "needs_plate": False})

    fallback = "full_color" if "full_color" in kit.logos else next(iter(kit.logos))
    if fallback not in available and available:
        fallback = max(scored, key=lambda s: s[1])[0]
    plate_ratio = _logo_contrast(kit, fallback, "#ffffff")
    return kit.logos[fallback].model_copy(update={"contrast": plate_ratio, "needs_plate": True})


def pick_full_logo(kit: BrandKit, background_hex: str) -> LogoVariant:
    """The full-colour logo for a title card, outro or thumbnail on ``background_hex`` (Req 27.13).

    Always ``full_color``. ``needs_plate`` is True exactly when its contrast is below 3:1, the
    same comparison ``pick_logo`` makes, so the plate is drawn the same way.
    """
    ratio = _logo_contrast(kit, "full_color", background_hex)
    return kit.logos["full_color"].model_copy(
        update={"contrast": ratio, "needs_plate": ratio < AA_GRAPHICS}
    )
