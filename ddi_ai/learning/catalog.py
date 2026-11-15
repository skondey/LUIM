"""The My learning list and the course facts learning records need (design Part E).

My learning list (Req 9.5, 12.2-12.4)
    :meth:`LearningCatalog.my_learning` returns the courses the caller may view:
    ``CatalogueService.my_courses()`` (catalogue courses covered by an active Entitlement and
    the caller's own custom courses) together with every stored course when the role bypass
    of ``COURSE_CONTENT`` applies (Admins, and Authors because the policy is a production
    policy). A stored course is one with ``courses/<slug>/spec/course.json`` in file storage.
    Preview_Lessons grant nothing here: Course_Progress is never shown without an
    Entitlement (Req 16.2), so a course the caller can only preview is not in the list and
    cannot get Lesson_Completions.

Lesson ids (Req 15.7, 15.8)
    The current lesson set of a course is read from ``courses/<slug>/spec/course.json``, in
    season order and then lesson order. Lesson ids follow the course schema (``sNNeMM``);
    anything else is ignored. When the file does not exist, the ``course_json`` stored with
    the course row is used. Parsed files are cached by the stored file's ETag
    (``FileStorage.etag`` when the backend has it, else the SHA-256 of the bytes), so a
    changed lesson set is seen on the next request and an unchanged file is not parsed again.

Card fields (Req 12.5, 12.6)
    ``title``, ``level``, ``hours`` (``spec/course_meta.json`` ``hours``, else the optional
    ``run_hours`` lookup, which the wiring points at the course's first run ``params.hours``),
    ``seasons`` (the seasons plus the capstone, as ``Course.total_seasons``) and ``icon``: the
    course's subject theme (the research-domain classifier and keyword table of
    :mod:`ddi_ai.brand.kit`, over ``program_name`` then the title) mapped to a glyph through
    the ``course_icons`` table of ``config/branding/icon_set.json``. Only glyphs of the
    Allowed_Icon_Set are used; an unknown theme uses the ``default`` glyph.

Labs and quizzes (Req 15.3, decision r)
    A lesson has a lab when its ``assets.sandbox_spec`` names a file. A season has a quiz when
    its ``quiz`` has at least one question or names a stored quiz asset.

File storage is blocking; the async methods run it in a worker thread.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
import time
from collections import OrderedDict
from dataclasses import replace
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ddi_ai.access.model import ADMIN, AUTHOR, Subject

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.billing.catalogue import CatalogueEntry, CatalogueService
    from ddi_ai.storage.files import FileStorage

__all__ = [
    "BYPASS_ROLES",
    "COURSES_PREFIX",
    "DEFAULT_ICON_KEY",
    "DEFAULT_ICON_SET_FILE",
    "MAX_HOURS",
    "CourseFacts",
    "LearningCatalog",
    "LearningCourse",
    "SeasonFacts",
    "course_icon",
    "course_key",
    "is_course_slug",
    "is_lesson_id",
    "load_course_icons",
    "meta_key",
    "parse_course_facts",
    "parse_hours",
    "season_of_lesson",
    "subject_theme",
]

logger = logging.getLogger(__name__)

COURSES_PREFIX = "courses"
SLUG_MAX = 255  # courses.slug / learning-record course_slug columns
LESSON_ID_MAX = 32  # lesson_completions.lesson_id
MAX_HOURS = 500  # the Program_Builder ``hours`` limit
# Roles that reach every stored course through the COURSE_CONTENT role bypass (production policy).
BYPASS_ROLES = frozenset({ADMIN, AUTHOR})
DEFAULT_ICON_KEY = "default"
DEFAULT_ICON_SET_FILE = Path(__file__).resolve().parents[2] / "config" / "branding" / "icon_set.json"
ICON_SET_VERSION = 1
STORED_LIST_TTL_S = 30.0  # how long the list of stored course slugs is reused
CACHE_SIZE = 512  # parsed course files kept

_SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_LESSON_ID_RE = re.compile(r"s(\d{2})e\d{2}")
_MISS = object()


def is_course_slug(value: object) -> bool:
    """The slug rule of ``courses.slug`` (and the ``course_slug`` CHECK of migration 0012)."""
    return isinstance(value, str) and len(value) <= SLUG_MAX and _SLUG_RE.fullmatch(value) is not None


def is_lesson_id(value: object) -> bool:
    """A lesson id of the course schema: ``sNNeMM``."""
    return isinstance(value, str) and len(value) <= LESSON_ID_MAX and _LESSON_ID_RE.fullmatch(value) is not None


def season_of_lesson(lesson_id: str) -> int | None:
    """Season number encoded in a lesson id (``s03e02`` -> 3)."""
    match = _LESSON_ID_RE.fullmatch(lesson_id) if isinstance(lesson_id, str) else None
    return int(match.group(1)) if match else None


def course_key(slug: str) -> str:
    return f"{COURSES_PREFIX}/{slug}/spec/course.json"


def meta_key(slug: str) -> str:
    return f"{COURSES_PREFIX}/{slug}/spec/course_meta.json"


# --------------------------------------------------------------------------- #
# Course facts
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class SeasonFacts:
    number: int
    title: str
    lesson_ids: tuple[str, ...]
    has_quiz: bool


@dataclass(frozen=True, slots=True)
class CourseFacts:
    """What learning records need from one course document."""

    slug: str
    title: str
    program_name: str
    level: str | None
    seasons: tuple[SeasonFacts, ...]
    lab_lessons: frozenset[str] = frozenset()
    has_capstone: bool = False

    @property
    def lesson_ids(self) -> tuple[str, ...]:
        """Current lessons in season order, then lesson order."""
        return tuple(lid for season in self.seasons for lid in season.lesson_ids)

    @property
    def lesson_set(self) -> frozenset[str]:
        return frozenset(self.lesson_ids)

    @property
    def total_seasons(self) -> int:
        """Seasons plus the capstone, as ``Course.total_seasons``."""
        return len(self.seasons) + (1 if self.has_capstone else 0)

    def season_of(self, lesson_id: str) -> int | None:
        for season in self.seasons:
            if lesson_id in season.lesson_ids:
                return season.number
        return None

    def has_lab(self, lesson_id: str) -> bool:
        return lesson_id in self.lab_lessons

    def has_quiz(self, season: int) -> bool:
        return any(s.number == season and s.has_quiz for s in self.seasons)


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: object) -> list[Any]:
    return list(value) if isinstance(value, list | tuple) else []


def _text(value: object) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _has_quiz(quiz: object) -> bool:
    data = _mapping(quiz)
    if any(isinstance(q, Mapping) for q in _list(data.get("questions"))):
        return True
    asset = data.get("asset")
    return isinstance(asset, str) and bool(asset.strip())


def parse_course_facts(slug: str, doc: object, *, fallback_title: str | None = None) -> CourseFacts | None:
    """Facts of a ``course.json`` tree; ``None`` when it is not a course document.

    Lesson ids that do not match ``sNNeMM`` and repeated ids are skipped, so the lesson set
    only ever holds ids a Lesson_Completion can be stored for.
    """
    if not isinstance(doc, Mapping) or not is_course_slug(slug):
        return None
    title = _text(doc.get("title")) or _text(fallback_title)
    if not title:
        return None
    seen: set[str] = set()
    labs: set[str] = set()
    seasons: list[SeasonFacts] = []
    for index, raw in enumerate(_list(doc.get("seasons"))):
        season = _mapping(raw)
        number = season.get("number")
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            number = index + 1
        ids: list[str] = []
        for lesson in _list(season.get("lessons")):
            lesson = _mapping(lesson)
            lid = lesson.get("id")
            if not is_lesson_id(lid) or lid in seen:
                continue
            seen.add(lid)
            ids.append(lid)
            spec = _mapping(lesson.get("assets")).get("sandbox_spec")
            if isinstance(spec, str) and spec.strip():
                labs.add(lid)
        seasons.append(SeasonFacts(number, _text(season.get("title")), tuple(ids), _has_quiz(season.get("quiz"))))
    level = doc.get("level")
    return CourseFacts(
        slug=slug,
        title=title,
        program_name=_text(doc.get("program_name")),
        level=level if isinstance(level, str) and level else None,
        seasons=tuple(seasons),
        lab_lessons=frozenset(labs),
        has_capstone=isinstance(doc.get("capstone"), Mapping),
    )


def parse_hours(doc: object) -> int | float | None:
    """``hours`` of ``spec/course_meta.json``: a number greater than 0 and at most 500."""
    value = _mapping(doc).get("hours")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not 0 < value <= MAX_HOURS:  # also refuses NaN and infinities
        return None
    return int(value) if float(value).is_integer() else float(value)


# --------------------------------------------------------------------------- #
# Icons
# --------------------------------------------------------------------------- #


def load_course_icons(path: str | Path = DEFAULT_ICON_SET_FILE) -> dict[str, str]:
    """``subject theme -> glyph`` from ``icon_set.json``; only Allowed_Icon_Set glyphs are kept.

    Raises ``ValueError`` when the file is unusable or has no ``default`` entry.
    """
    doc = json.loads(Path(path).read_text("utf-8"))
    if not isinstance(doc, Mapping) or doc.get("version") != ICON_SET_VERSION:
        raise ValueError(f"{path}: unsupported icon set version")
    glyphs = {g for g in _list(doc.get("glyphs")) if isinstance(g, str)}
    icons = {
        str(k): v
        for k, v in _mapping(doc.get("course_icons")).items()
        if isinstance(k, str) and isinstance(v, str) and v in glyphs
    }
    if DEFAULT_ICON_KEY not in icons:
        raise ValueError(f"{path}: course_icons needs a '{DEFAULT_ICON_KEY}' glyph from the icon set")
    return icons


def subject_theme(program_name: str | None, title: str | None = None) -> str:
    """Subject theme name of a course: research domain first, then the keyword table."""
    try:
        from ddi_ai.agents.domains import classify_program
        from ddi_ai.brand.kit import DEFAULT_THEME, DOMAIN_TO_THEME, match_theme_name
    except Exception:  # noqa: BLE001 - an icon is cosmetic; never fail the list for it
        return DEFAULT_ICON_KEY
    texts = [t for t in (program_name, title) if isinstance(t, str) and t.strip()]
    try:
        for text in texts:
            name = DOMAIN_TO_THEME.get(classify_program(text), "other")
            if name != "other":
                return name
        for text in texts:
            name = match_theme_name(text)
            if name:
                return name
    except Exception:  # noqa: BLE001
        logger.warning("subject theme lookup failed; using the default icon")
    return DEFAULT_THEME


def course_icon(icons: Mapping[str, str], program_name: str | None, title: str | None = None) -> str:
    """The glyph for the course's subject theme, else the ``default`` glyph."""
    theme = subject_theme(program_name, title)
    return icons.get(theme) or icons.get(DEFAULT_ICON_KEY, "")


# --------------------------------------------------------------------------- #
# Catalog
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class LearningCourse:
    """One course of the My learning list with its card fields."""

    slug: str
    title: str
    level: str | None
    hours: int | float | None
    seasons: int
    icon: str
    program_name: str
    facts: CourseFacts

    @property
    def lesson_ids(self) -> tuple[str, ...]:
        return self.facts.lesson_ids

    def card(self) -> dict[str, Any]:
        """Card fields of Req 12.5 (plain values; the view renders them as text)."""
        return {
            "slug": self.slug,
            "title": self.title,
            "level": self.level,
            "hours": self.hours,
            "seasons": self.seasons,
            "icon": self.icon,
        }


class LearningCatalog:
    """My learning list, current lesson sets and card fields (see the module docstring).

    ``catalogue`` may be ``None`` (DB-less development): then only the role bypass lists
    courses. ``run_hours(slug)`` is a blocking lookup of the first run's ``params.hours``.
    """

    def __init__(
        self,
        catalogue: CatalogueService | None,
        storage: FileStorage,
        *,
        icons: Mapping[str, str] | None = None,
        run_hours: Callable[[str], object] | None = None,
        cache_size: int = CACHE_SIZE,
        stored_ttl_s: float = STORED_LIST_TTL_S,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if cache_size < 1:
            raise ValueError("cache_size must be at least 1")
        self.catalogue = catalogue
        self.storage = storage
        self.icons = dict(icons) if icons is not None else load_course_icons()
        self.run_hours = run_hours
        self._cache_size = cache_size
        self._cache: OrderedDict[str, tuple[str, Any]] = OrderedDict()
        self._lock = threading.Lock()
        self._stored_ttl = stored_ttl_s
        self._monotonic = monotonic
        self._stored: tuple[float, tuple[str, ...]] | None = None

    # ------------------------------------------------------------- cache

    def _cache_get(self, key: str, tag: str) -> Any:
        with self._lock:
            hit = self._cache.get(key)
            if hit is None or hit[0] != tag:
                return _MISS
            self._cache.move_to_end(key)
            return hit[1]

    def _cache_put(self, key: str, tag: str, value: Any) -> None:
        with self._lock:
            self._cache[key] = (tag, value)
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)

    def _forget(self, key: str) -> None:
        with self._lock:
            self._cache.pop(key, None)

    def _read(self, key: str) -> bytes | None:
        try:
            return self.storage.read_bytes(key)
        except FileNotFoundError:
            return None

    def _cached(self, key: str, parse: Callable[[object], Any]) -> Any:
        """``parse(json of key)``, reused while the stored file's ETag is unchanged; ``None`` if missing."""
        etag_fn = getattr(self.storage, "etag", None)
        if callable(etag_fn):
            tag = etag_fn(key)
            if tag is None:
                self._forget(key)
                return None
            hit = self._cache_get(key, str(tag))
            if hit is not _MISS:
                return hit
            data = self._read(key)
            if data is None:
                self._forget(key)
                return None
        else:
            data = self._read(key)
            if data is None:
                self._forget(key)
                return None
            tag = '"' + hashlib.sha256(data).hexdigest() + '"'
            hit = self._cache_get(key, tag)
            if hit is not _MISS:
                return hit
        try:
            doc: object = json.loads(data)
        except (ValueError, UnicodeDecodeError):
            logger.warning("unreadable course file %s; ignoring it", key)
            doc = None
        value = parse(doc)
        self._cache_put(key, str(tag), value)
        return value

    # ------------------------------------------------------------- facts (blocking)

    def facts(self, slug: str) -> CourseFacts | None:
        """Facts of ``courses/<slug>/spec/course.json``; ``None`` when absent or not a course."""
        if not is_course_slug(slug):
            return None
        return self._cached(course_key(slug), lambda doc: parse_course_facts(slug, doc))

    def hours(self, slug: str) -> int | float | None:
        if not is_course_slug(slug):
            return None
        value = self._cached(meta_key(slug), parse_hours)
        if value is None and self.run_hours is not None:
            try:
                value = parse_hours({"hours": self.run_hours(slug)})
            except Exception as exc:  # noqa: BLE001 - the card omits the length (Req 12.6)
                logger.warning("run hours lookup failed (%s)", type(exc).__name__)
                value = None
        return value

    def stored_slugs(self) -> tuple[str, ...]:
        """Slugs with ``courses/<slug>/spec/course.json`` (reused for a few seconds)."""
        now = self._monotonic()
        cached = self._stored
        if cached is not None and now - cached[0] < self._stored_ttl:
            return cached[1]
        slugs: set[str] = set()
        for key in self.storage.list(f"{COURSES_PREFIX}/"):
            parts = key.split("/")
            if len(parts) == 4 and parts[0] == COURSES_PREFIX and parts[2:] == ["spec", "course.json"]:
                if is_course_slug(parts[1]):
                    slugs.add(parts[1])
        result = tuple(sorted(slugs))
        self._stored = (now, result)
        return result

    def _course(self, facts: CourseFacts, *, level: str | None = None, title: str | None = None) -> LearningCourse:
        shown = title or facts.title
        return LearningCourse(
            slug=facts.slug,
            title=shown,
            level=facts.level or level,
            hours=self.hours(facts.slug),
            seasons=facts.total_seasons,
            icon=course_icon(self.icons, facts.program_name, shown),
            program_name=facts.program_name,
            facts=facts,
        )

    def _from_entry(self, entry: CatalogueEntry) -> LearningCourse | None:
        slug = entry.slug
        facts = self.facts(slug)  # the stored file is the current version (title edits, lesson set)
        if facts is None:
            facts = parse_course_facts(slug, entry.course.course_json, fallback_title=entry.course.title)
        if facts is None:
            return None
        course = self._course(facts, level=entry.course.level)
        # The catalogue row's level is authoritative over the level in course_json.
        return replace(course, level=entry.course.level or course.level)

    def _build(self, entries: Iterable[CatalogueEntry], bypass: bool) -> list[LearningCourse]:
        out: dict[str, LearningCourse] = {}
        for entry in entries:
            course = self._from_entry(entry)
            if course is not None:
                out[course.slug] = course
        if bypass:
            for slug in self.stored_slugs():
                if slug in out:
                    continue
                facts = self.facts(slug)
                if facts is not None:
                    out[slug] = self._course(facts)
        return list(out.values())

    # ------------------------------------------------------------- async API

    async def my_learning(self, subject: Subject, now: datetime | None = None) -> list[LearningCourse]:
        """Every course the caller may view, unordered (the service orders it)."""
        if not subject.user_id:
            return []
        entries: list[CatalogueEntry] = []
        if self.catalogue is not None:
            mine = await self.catalogue.my_courses(subject.user_id, subject.entitlements, now=now)
            entries = list(mine.courses)
        return await asyncio.to_thread(self._build, entries, subject.role in BYPASS_ROLES)

    async def course(self, subject: Subject, slug: str, now: datetime | None = None) -> LearningCourse | None:
        """The course when it is in the caller's My learning list, else ``None``."""
        if not is_course_slug(slug):
            return None
        for course in await self.my_learning(subject, now):
            if course.slug == slug:
                return course
        return None

    async def listed_slugs(self) -> frozenset[str]:
        """Slugs the public Catalogue lists right now."""
        if self.catalogue is None:
            return frozenset()
        return frozenset(e.slug for e in await self.catalogue.listed())

    async def visible(self, subject: Subject, slug: str, now: datetime | None = None) -> bool:
        """Whether the caller can see the course: in My learning, or listed in the Catalogue."""
        if not is_course_slug(slug):
            return False
        if await self.course(subject, slug, now) is not None:
            return True
        return slug in await self.listed_slugs()
