"""Catalogue listing, my-courses and Preview_Lessons (paid-access task 10.1; Req 7.1, 10.1-10.7, 11.7).

Data
    ``course_listings`` (migration 0007) holds the sale and ownership state of a
    course by slug: ``kind`` (``catalogue`` | ``custom``), ``owner_user_id``
    (custom only), ``for_sale`` (catalogue only) and ``preview_lessons`` (lesson
    ids). ``courses`` holds the title, status, level and the ``course_json``
    tree. A :class:`CatalogueEntry` is one listing joined to its course row; a
    listing without a course row, or a course without a listing, is no entry.

Listing rule (Req 10.1, 10.5)
    A course is in the public Catalogue exactly when its listing is
    ``kind='catalogue'`` and ``for_sale``, the course status is ``published``,
    and a valid per-course Plan (:func:`ddi_ai.billing.plans.load_plans`) names
    the slug (:func:`is_listed`). The list is computed on every request, so an
    unpublished or unmarked course drops out on the next request.

Public summary (Req 7.1, 10.2)
    :func:`public_summary` returns only: slug, title, summary (at most
    :data:`SUMMARY_MAX` characters), level, lesson count, total duration in
    whole minutes, thumbnail (relative path and non-empty alt text, or
    ``None``), and the Plan id, price text and currency from configuration.
    Lessons have no publish state of their own: a published course publishes all
    of its lessons, so the lesson count is the number of lessons in
    ``course_json`` and the duration is the sum of their recorded
    ``duration_minutes``, rounded half up to a whole minute.

My courses (Req 10.3, 10.4, 10.6, 11.7)
    A Learner's list is {catalogue courses covered by an Entitlement active now}
    ∪ {the Learner's own custom courses} (:func:`select_my_courses`):

    - a ``course`` Entitlement covers that slug; an ``all_catalogue``
      Entitlement covers every ``kind='catalogue'`` listing;
    - coverage ignores ``for_sale`` and the course status, so unlisting a
      course keeps it for Learners who hold access (Req 10.5);
    - only ``kind='catalogue'`` listings can be covered by an Entitlement and
      only listings with ``owner_user_id`` = the Learner count as owned, so no
      list contains another user's custom course (Req 10.4, 11.7);
    - Entitlements are re-checked against the service clock, so an expired or
      revoked one stops counting on the next request (Req 10.6).

Preview_Lessons (Req 7.10, 10.4)
    :func:`preview_lesson_ids` keeps the listing's preview ids that are
    well-formed lesson ids present in the course. :func:`preview_assets` turns
    them into the course-relative file paths a Preview_Lesson opens: its video
    and captions (``videos/<id>.mp4|.webm|.vtt|.srt`` plus any video and caption
    keys recorded on the lesson). ``GET /api/me/courses`` lists the previews of
    publicly listed courses the Learner does not already have.

Custom courses (Req 10.7, 11.7)
    :meth:`CatalogueStore.register_custom_course` creates the
    ``kind='custom'`` listing with ``owner_user_id`` before a Program_Builder
    run writes its course. It is idempotent for the same owner and raises
    :class:`ListingConflict` when the slug is already listed, owned by someone
    else or used by an existing course row, so a run can never take over another
    course.

Backends
    :class:`InMemoryCatalogueStore` (tests, DB-less development) and
    :class:`SqlCatalogueStore` (``course_listings`` joined to ``courses``; own
    sessions, reads only, except the registration transaction).
"""

from __future__ import annotations

import re
import threading
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal, Protocol

from ddi_ai.access.model import Entitlement
from ddi_ai.billing.plans import Plan, load_plans

__all__ = [
    "LISTING_KINDS",
    "MY_COURSE_FIELDS",
    "PREVIEW_MEDIA_SUFFIXES",
    "PUBLIC_FIELDS",
    "SUMMARY_MAX",
    "CatalogueCoverage",
    "CatalogueEntry",
    "CatalogueError",
    "CatalogueService",
    "CatalogueStore",
    "CourseListing",
    "CourseRecord",
    "InMemoryCatalogueStore",
    "ListingConflict",
    "ListingKind",
    "MyCourses",
    "SqlCatalogueStore",
    "course_duration_minutes",
    "course_lesson_count",
    "course_lesson_ids",
    "course_plans",
    "course_summary_text",
    "course_thumbnail",
    "entitled_coverage",
    "is_listed",
    "my_course_view",
    "preview_assets",
    "preview_lesson_ids",
    "preview_lessons",
    "public_summary",
    "select_my_courses",
    "truncate_summary",
]

ListingKind = Literal["catalogue", "custom"]
# Same values as ddi_ai.db.tables.COURSE_LISTING_KINDS (not imported: no SQLAlchemy here).
LISTING_KINDS: tuple[str, ...] = ("catalogue", "custom")
PUBLISHED = "published"
SUMMARY_MAX = 300
ELLIPSIS = "\u2026"
COURSES_PREFIX = "courses"
PREVIEW_MEDIA_DIR = "videos"
PREVIEW_MEDIA_SUFFIXES: tuple[str, ...] = (".mp4", ".webm", ".vtt", ".srt")
_PREVIEW_ASSET_FIELDS = ("video", "captions_vtt", "captions_srt")

_SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_SLUG_MAX = 255
_LESSON_ID_RE = re.compile(r"s\d{2}e\d{2}")
_WS_RE = re.compile(r"\s+")

PUBLIC_FIELDS: frozenset[str] = frozenset(
    {
        "slug", "title", "summary", "level", "lesson_count", "duration_minutes", "thumbnail",
        "plan_id", "price", "currency",
    }
)
MY_COURSE_FIELDS: frozenset[str] = frozenset(
    {"slug", "kind", "title", "summary", "level", "lesson_count", "duration_minutes", "thumbnail"}
)


# --- errors -------------------------------------------------------------------------------


class CatalogueError(Exception):
    """Base class: the operation was refused and nothing was written."""


class ListingConflict(CatalogueError):
    """The slug is already listed, owned by another user or used by an existing course."""


# --- records ------------------------------------------------------------------------------


def _uid_text(value: object, name: str = "user_id") -> str:
    """Canonical UUID text, or ``ValueError``."""
    try:
        return str(value if isinstance(value, uuid.UUID) else uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError(f"{name} must be a UUID") from exc


def _check_slug(slug: object) -> str:
    if not isinstance(slug, str) or len(slug) > _SLUG_MAX or not _SLUG_RE.fullmatch(slug):
        raise ValueError(f"invalid course slug {slug!r}")
    return slug


@dataclass(frozen=True)
class CourseListing:
    """One ``course_listings`` row (same CHECK rules as the table)."""

    slug: str
    kind: ListingKind
    owner_user_id: str | None = None
    for_sale: bool = False
    preview_lessons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in LISTING_KINDS:
            raise ValueError(f"listing kind must be one of {', '.join(LISTING_KINDS)}, got {self.kind!r}")
        if self.kind == "custom":
            if self.owner_user_id is None:
                raise ValueError("a custom course listing needs owner_user_id")
            if self.for_sale:
                raise ValueError("a custom course cannot be for sale")
            object.__setattr__(self, "owner_user_id", _uid_text(self.owner_user_id, "owner_user_id"))
        elif self.owner_user_id is not None:
            raise ValueError("a catalogue listing has no owner")
        object.__setattr__(self, "preview_lessons", tuple(str(x) for x in self.preview_lessons))

    @classmethod
    def custom(cls, slug: str, owner_user_id: object) -> CourseListing:
        return cls(slug=_check_slug(slug), kind="custom", owner_user_id=_uid_text(owner_user_id, "owner_user_id"))

    def owned_by(self, user_id: object) -> bool:
        if self.kind != "custom" or self.owner_user_id is None:
            return False
        try:
            return self.owner_user_id == _uid_text(user_id)
        except ValueError:
            return False


@dataclass(frozen=True)
class CourseRecord:
    """The ``courses`` columns the Catalogue reads."""

    slug: str
    title: str
    status: str
    level: str | None = None
    course_json: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CatalogueEntry:
    """A listing joined to its course row (same slug)."""

    listing: CourseListing
    course: CourseRecord

    @property
    def slug(self) -> str:
        return self.listing.slug


def _sort_key(entry: CatalogueEntry) -> tuple[str, str]:
    return (entry.course.title.casefold(), entry.slug)


# --- plans and the listing rule ------------------------------------------------------------


def course_plans(plans: Iterable[Plan]) -> dict[str, Plan]:
    """Per-course Plans by course slug; the first valid Plan for a slug wins (as checkout's refs)."""
    out: dict[str, Plan] = {}
    for plan in plans:
        if plan.type == "course" and plan.course_slug and plan.course_slug not in out:
            out[plan.course_slug] = plan
    return out


def is_listed(entry: CatalogueEntry, plans_by_slug: Mapping[str, Plan]) -> bool:
    """Published ∧ for sale ∧ a valid per-course Plan names the slug (Req 10.1)."""
    return (
        entry.listing.kind == "catalogue"
        and entry.listing.for_sale
        and entry.course.slug == entry.listing.slug
        and entry.course.status == PUBLISHED
        and entry.slug in plans_by_slug
    )


# --- course facts from course_json ---------------------------------------------------------


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: object) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _lessons(course_json: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    lessons: list[Mapping[str, Any]] = []
    for season in _list(_mapping(course_json).get("seasons")):
        lessons.extend(x for x in _list(_mapping(season).get("lessons")) if isinstance(x, Mapping))
    return lessons


def course_lesson_ids(course_json: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(
        lid for lesson in _lessons(course_json)
        if isinstance(lid := lesson.get("id"), str) and _LESSON_ID_RE.fullmatch(lid)
    )


def course_lesson_count(course_json: Mapping[str, Any]) -> int:
    """Lessons in the course (a published course publishes all of its lessons)."""
    return len(_lessons(course_json))


def _minutes(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return Decimal(0)
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return Decimal(0)
    return number if number.is_finite() and number > 0 else Decimal(0)


def course_duration_minutes(course_json: Mapping[str, Any]) -> int:
    """Sum of the lessons' recorded durations, rounded half up to a whole minute (Req 10.2)."""
    total = sum((_minutes(lesson.get("duration_minutes")) for lesson in _lessons(course_json)), Decimal(0))
    return int(total.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _clean(text: object) -> str:
    return _WS_RE.sub(" ", text).strip() if isinstance(text, str) else ""


def truncate_summary(text: str, limit: int = SUMMARY_MAX) -> str:
    """``text`` with whitespace collapsed, cut at a word boundary to at most ``limit`` characters."""
    text = _clean(text)
    if len(text) <= limit:
        return text
    cut = text[: limit - len(ELLIPSIS)]
    space = cut.rfind(" ")
    if space >= limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:.-") + ELLIPSIS


def course_summary_text(course_json: Mapping[str, Any]) -> str:
    """Summary of at most :data:`SUMMARY_MAX` characters (Req 10.2).

    First non-empty of: a ``summary`` or ``description`` key, the first season
    summary, the learning outcome descriptions joined by ``"; "``.
    """
    data = _mapping(course_json)
    for key in ("summary", "description"):
        if text := _clean(data.get(key)):
            return truncate_summary(text)
    for season in _list(data.get("seasons")):
        if text := _clean(_mapping(season).get("summary")):
            return truncate_summary(text)
    outcomes = [_clean(_mapping(o).get("description")) for o in _list(data.get("learning_outcomes"))]
    return truncate_summary("; ".join(o for o in outcomes if o))


def _course_relative(slug: str, key: object) -> str | None:
    """A storage key as a path inside ``courses/<slug>/``; ``None`` for another course's or unsafe keys."""
    if not isinstance(key, str) or not key.strip():
        return None
    key = key.strip().lstrip("/")
    if key.startswith(f"{COURSES_PREFIX}/"):
        prefix = f"{COURSES_PREFIX}/{slug}/"
        if not key.startswith(prefix):
            return None
        key = key[len(prefix):]
    parts = key.split("/")
    if not key or "\\" in key or any(p in ("", ".", "..") for p in parts):
        return None
    return key


def course_thumbnail(slug: str, course_json: Mapping[str, Any]) -> dict[str, str] | None:
    """Promo thumbnail, else the first season's, else the first lesson's; only with alt text (Req 10.2)."""
    data = _mapping(course_json)
    seasons = _list(data.get("seasons"))
    lessons = _lessons(data)
    candidates = [
        data.get("promo_thumbnail"),
        _mapping(seasons[0]).get("thumbnail") if seasons else None,
        _mapping(lessons[0].get("assets")).get("thumbnail") if lessons else None,
    ]
    for candidate in candidates:
        thumb = _mapping(candidate)
        path = _course_relative(slug, thumb.get("key"))
        alt = _clean(thumb.get("alt_text"))
        if path is not None and alt:
            return {"path": path, "alt_text": alt}
    return None


def _course_facts(entry: CatalogueEntry) -> dict[str, Any]:
    data = entry.course.course_json
    return {
        "slug": entry.slug,
        "title": entry.course.title,
        "summary": course_summary_text(data),
        "level": entry.course.level,
        "lesson_count": course_lesson_count(data),
        "duration_minutes": course_duration_minutes(data),
        "thumbnail": course_thumbnail(entry.slug, data),
    }


def public_summary(entry: CatalogueEntry, plan: Plan) -> dict[str, Any]:
    """Only the :data:`PUBLIC_FIELDS` (Req 7.1, 10.2); price text exactly as configured."""
    return {**_course_facts(entry), "plan_id": plan.id, "price": plan.price_text, "currency": plan.currency}


def my_course_view(entry: CatalogueEntry) -> dict[str, Any]:
    """One item of the Learner's courses list (:data:`MY_COURSE_FIELDS`)."""
    return {**_course_facts(entry), "kind": entry.listing.kind}


# --- Preview_Lessons -----------------------------------------------------------------------


def preview_lesson_ids(entry: CatalogueEntry) -> tuple[str, ...]:
    """The listing's Preview_Lessons that exist in the course (catalogue courses only, Req 7.10)."""
    if entry.listing.kind != "catalogue":
        return ()
    existing = set(course_lesson_ids(entry.course.course_json))
    seen: list[str] = []
    for lid in entry.listing.preview_lessons:
        if lid in existing and lid not in seen:
            seen.append(lid)
    return tuple(seen)


def preview_lessons(entry: CatalogueEntry, lesson_ids: Iterable[str]) -> list[dict[str, str]]:
    """``[{id, title}]`` of ``lesson_ids`` in that order; titles as plain text (``""`` when absent).

    The course outline's purchase prompt links these Preview_Lessons (luim Req 13.6, 13.8).
    """
    titles: dict[str, str] = {}
    for lesson in _lessons(entry.course.course_json):
        lid = lesson.get("id")
        if isinstance(lid, str) and lid not in titles:
            titles[lid] = _clean(lesson.get("title"))
    return [{"id": lid, "title": titles.get(lid, "")} for lid in lesson_ids]


def preview_assets(entry: CatalogueEntry) -> frozenset[str]:
    """Course-relative paths of the Preview_Lessons' videos and captions (Req 7.10)."""
    ids = set(preview_lesson_ids(entry))
    if not ids:
        return frozenset()
    paths = {f"{PREVIEW_MEDIA_DIR}/{lid}{suffix}" for lid in ids for suffix in PREVIEW_MEDIA_SUFFIXES}
    for lesson in _lessons(entry.course.course_json):
        if lesson.get("id") not in ids:
            continue
        assets = _mapping(lesson.get("assets"))
        for name in _PREVIEW_ASSET_FIELDS:
            path = _course_relative(entry.slug, assets.get(name))
            if path is not None:
                paths.add(path)
    return frozenset(paths)


# --- my courses ----------------------------------------------------------------------------


@dataclass(frozen=True)
class CatalogueCoverage:
    """Catalogue slugs covered by a user's active Entitlements."""

    all_catalogue: bool = False
    slugs: frozenset[str] = frozenset()

    def covers(self, slug: str) -> bool:
        return self.all_catalogue or slug in self.slugs

    @property
    def empty(self) -> bool:
        return not self.all_catalogue and not self.slugs


def entitled_coverage(entitlements: Iterable[Entitlement], now: datetime) -> CatalogueCoverage:
    """Coverage of the Entitlements active at ``now`` (Req 7.2, 10.3, 10.6)."""
    all_catalogue = False
    slugs: set[str] = set()
    for ent in entitlements:
        if not ent.is_active(now):
            continue
        if ent.scope.kind == "all_catalogue":
            all_catalogue = True
        elif ent.scope.kind == "course" and ent.scope.ref:
            slugs.add(ent.scope.ref)
    return CatalogueCoverage(all_catalogue=all_catalogue, slugs=frozenset(slugs))


def select_my_courses(
    user_id: object,
    catalogue_entries: Iterable[CatalogueEntry],
    owned_entries: Iterable[CatalogueEntry],
    coverage: CatalogueCoverage,
) -> list[CatalogueEntry]:
    """Covered catalogue courses ∪ the user's own custom courses, by title then slug (Req 10.4)."""
    chosen: dict[str, CatalogueEntry] = {}
    for entry in catalogue_entries:
        if entry.listing.kind == "catalogue" and coverage.covers(entry.slug):
            chosen[entry.slug] = entry
    for entry in owned_entries:
        if entry.listing.owned_by(user_id):
            chosen[entry.slug] = entry
    return sorted(chosen.values(), key=_sort_key)


@dataclass(frozen=True)
class MyCourses:
    courses: tuple[CatalogueEntry, ...]
    previews: tuple[tuple[CatalogueEntry, tuple[str, ...]], ...] = ()

    @property
    def slugs(self) -> list[str]:
        return [e.slug for e in self.courses]

    def body(self) -> dict[str, Any]:
        return {
            "courses": [my_course_view(e) for e in self.courses],
            "previews": [
                {
                    "slug": e.slug,
                    "title": e.course.title,
                    "lesson_ids": list(ids),
                    "lessons": preview_lessons(e, ids),  # luim task 5.7 (Req 13.6, 13.8)
                }
                for e, ids in self.previews
            ],
        }


# --- store protocol ------------------------------------------------------------------------


class CatalogueStore(Protocol):
    async def catalogue_entries(
        self, slugs: Collection[str] | None = None, *, for_sale_only: bool = False
    ) -> list[CatalogueEntry]:
        """``kind='catalogue'`` entries; ``slugs=None`` means all. ``for_sale_only`` also
        requires ``for_sale`` and a published course (the caller re-checks the rule)."""
        ...

    async def owned_entries(self, owner_user_id: str) -> list[CatalogueEntry]:
        """``kind='custom'`` entries owned by the user."""
        ...

    async def register_custom_course(self, slug: str, owner_user_id: str) -> CourseListing:
        """Create the custom listing (idempotent for the same owner) or raise :class:`ListingConflict`."""
        ...


# --- service -------------------------------------------------------------------------------


def _utc_now() -> datetime:
    return datetime.now(UTC)


class CatalogueService:
    """Public Catalogue and my-courses over a :class:`CatalogueStore` and the configured Plans."""

    def __init__(
        self,
        store: CatalogueStore,
        plans: Iterable[Plan] = (),
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.store = store
        self._plans = course_plans(plans)
        self.clock = clock

    @classmethod
    def from_config(
        cls, config: Any, store: CatalogueStore, *, clock: Callable[[], datetime] = _utc_now
    ) -> CatalogueService:
        try:
            plans, _rejected = load_plans(config)
        except (TypeError, ValueError):
            plans = []  # a malformed plan list lists nothing (no valid Plan, Req 10.1)
        return cls(store, plans, clock=clock)

    @property
    def plans_by_slug(self) -> Mapping[str, Plan]:
        return dict(self._plans)

    async def listed(self) -> list[CatalogueEntry]:
        """Entries the public Catalogue lists right now (Req 10.1, 10.5)."""
        entries = await self.store.catalogue_entries(for_sale_only=True)
        return sorted((e for e in entries if is_listed(e, self._plans)), key=_sort_key)

    async def catalogue(self) -> list[dict[str, Any]]:
        """Public summaries of the listed courses (Req 7.1, 10.2)."""
        return [public_summary(e, self._plans[e.slug]) for e in await self.listed()]

    async def my_courses(
        self, user_id: object, entitlements: Iterable[Entitlement], now: datetime | None = None
    ) -> MyCourses:
        """The user's courses and the previews of listed courses they don't have (Req 10.3-10.6)."""
        uid = _uid_text(user_id)
        at = self.clock() if now is None else now
        coverage = entitled_coverage(entitlements, at)
        if coverage.all_catalogue:
            covered = await self.store.catalogue_entries()
        elif coverage.slugs:
            covered = await self.store.catalogue_entries(coverage.slugs)
        else:
            covered = []
        owned = await self.store.owned_entries(uid)
        courses = select_my_courses(uid, covered, owned, coverage)
        have = {e.slug for e in courses}
        previews = tuple(
            (e, ids) for e in await self.listed() if e.slug not in have and (ids := preview_lesson_ids(e))
        )
        return MyCourses(courses=tuple(courses), previews=previews)

    async def register_custom_course(self, slug: str, owner_user_id: object) -> CourseListing:
        """Record a Program_Builder course as the user's private custom course (Req 11.7)."""
        return await self.store.register_custom_course(_check_slug(slug), _uid_text(owner_user_id, "owner_user_id"))


# --- in-memory backend ---------------------------------------------------------------------


class InMemoryCatalogueStore:
    """Thread-safe in-memory listings and courses with the same rules as :class:`SqlCatalogueStore`."""

    def __init__(self, courses: Iterable[CourseRecord] = (), listings: Iterable[CourseListing] = ()) -> None:
        self._lock = threading.Lock()
        self._courses: dict[str, CourseRecord] = {c.slug: c for c in courses}
        self._listings: dict[str, CourseListing] = {x.slug: x for x in listings}

    def put_course(self, course: CourseRecord) -> None:
        with self._lock:
            self._courses[course.slug] = course

    def put_listing(self, listing: CourseListing) -> None:
        with self._lock:
            self._listings[listing.slug] = listing

    def remove_listing(self, slug: str) -> None:
        with self._lock:
            self._listings.pop(slug, None)

    def _entries(self, keep: Callable[[CourseListing, CourseRecord], bool]) -> list[CatalogueEntry]:
        with self._lock:
            pairs = [(x, self._courses.get(slug)) for slug, x in self._listings.items()]
        return [CatalogueEntry(x, c) for x, c in pairs if c is not None and keep(x, c)]

    async def catalogue_entries(
        self, slugs: Collection[str] | None = None, *, for_sale_only: bool = False
    ) -> list[CatalogueEntry]:
        wanted = None if slugs is None else set(slugs)
        return self._entries(
            lambda x, c: x.kind == "catalogue"
            and (wanted is None or x.slug in wanted)
            and (not for_sale_only or (x.for_sale and c.status == PUBLISHED))
        )

    async def owned_entries(self, owner_user_id: str) -> list[CatalogueEntry]:
        try:
            uid = _uid_text(owner_user_id)
        except ValueError:
            return []
        return self._entries(lambda x, _c: x.owned_by(uid))

    async def register_custom_course(self, slug: str, owner_user_id: str) -> CourseListing:
        listing = CourseListing.custom(slug, owner_user_id)
        with self._lock:
            existing = self._listings.get(slug)
            if existing is not None:
                if existing.owned_by(listing.owner_user_id):
                    return existing
                raise ListingConflict(f"course slug {slug!r} is not available")
            if slug in self._courses:
                raise ListingConflict(f"course slug {slug!r} is not available")
            self._listings[slug] = listing
            return listing


# --- PostgreSQL backend --------------------------------------------------------------------


def _tables() -> tuple[Any, Any]:
    from ddi_ai.db.tables import Course
    from ddi_ai.db.tables import CourseListing as CourseListingRow

    return CourseListingRow.__table__, Course.__table__


def _listing_from_row(row: Mapping[str, Any]) -> CourseListing:
    previews = row["preview_lessons"]
    return CourseListing(
        slug=row["slug"],
        kind=row["kind"],
        owner_user_id=None if row["owner_user_id"] is None else str(row["owner_user_id"]),
        for_sale=bool(row["for_sale"]),
        preview_lessons=tuple(x for x in _list(previews) if isinstance(x, str)),
    )


def _entry_from_row(row: Mapping[str, Any]) -> CatalogueEntry:
    listing = _listing_from_row(row)
    course = CourseRecord(
        slug=listing.slug,
        title=row["title"],
        status=row["status"],
        level=row["level"],
        course_json=_mapping(row["course_json"]),
    )
    return CatalogueEntry(listing, course)


class SqlCatalogueStore:
    """:class:`CatalogueStore` over ``course_listings`` joined to ``courses`` (own sessions)."""

    def __init__(self, sessionmaker: Callable[[], Any] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    @staticmethod
    def _joined_select() -> Any:
        from sqlalchemy import select

        listing, course = _tables()
        return (
            select(
                listing.c.slug, listing.c.kind, listing.c.owner_user_id, listing.c.for_sale,
                listing.c.preview_lessons, course.c.title, course.c.status, course.c.level, course.c.course_json,
            )
            .select_from(listing)
            .join(course, course.c.slug == listing.c.slug)
        )

    async def _fetch(self, stmt: Any) -> list[CatalogueEntry]:
        async with self._maker()() as session:
            rows = (await session.execute(stmt)).all()
        return [_entry_from_row(r._mapping) for r in rows]

    async def catalogue_entries(
        self, slugs: Collection[str] | None = None, *, for_sale_only: bool = False
    ) -> list[CatalogueEntry]:
        listing, course = _tables()
        stmt = self._joined_select().where(listing.c.kind == "catalogue")
        if slugs is not None:
            wanted = sorted(set(slugs))
            if not wanted:
                return []
            stmt = stmt.where(listing.c.slug.in_(wanted))
        if for_sale_only:
            stmt = stmt.where(listing.c.for_sale.is_(True), course.c.status == PUBLISHED)
        return await self._fetch(stmt)

    async def owned_entries(self, owner_user_id: str) -> list[CatalogueEntry]:
        try:
            uid = uuid.UUID(_uid_text(owner_user_id))
        except ValueError:
            return []
        listing, _course = _tables()
        stmt = self._joined_select().where(listing.c.kind == "custom", listing.c.owner_user_id == uid)
        return await self._fetch(stmt)

    async def register_custom_course(self, slug: str, owner_user_id: str) -> CourseListing:
        from sqlalchemy import select
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        wanted = CourseListing.custom(slug, owner_user_id)
        assert wanted.owner_user_id is not None
        uid = uuid.UUID(wanted.owner_user_id)
        listing, course = _tables()
        columns = (
            listing.c.slug, listing.c.kind, listing.c.owner_user_id, listing.c.for_sale, listing.c.preview_lessons,
        )
        async with self._maker()() as session, session.begin():
            existing = (
                await session.execute(select(*columns).where(listing.c.slug == slug).with_for_update())
            ).one_or_none()
            if existing is None:
                taken = (await session.execute(select(course.c.id).where(course.c.slug == slug))).first()
                if taken is not None:
                    raise ListingConflict(f"course slug {slug!r} is not available")
                inserted = (
                    await session.execute(
                        pg_insert(listing)
                        .values(
                            slug=slug, kind="custom", owner_user_id=uid, for_sale=False,
                            preview_lessons=[], updated_by="system",
                        )
                        .on_conflict_do_nothing(index_elements=[listing.c.slug])
                        .returning(*columns)
                    )
                ).one_or_none()
                if inserted is not None:
                    return _listing_from_row(inserted._mapping)
                # A concurrent registration won the insert: decide on its row.
                existing = (
                    await session.execute(select(*columns).where(listing.c.slug == slug))
                ).one_or_none()
            found = None if existing is None else _listing_from_row(existing._mapping)
            if found is not None and found.owned_by(uid):
                return found
            raise ListingConflict(f"course slug {slug!r} is not available")
