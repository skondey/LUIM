"""Learning_Service: completions, events, stats, My learning, Certificates, Saved_List, goals (design Part E).

Every method takes the caller's :class:`~ddi_ai.access.model.Subject`; the user id always
comes from it, never from a request body (Req 15.5). Routes (task 5.7) add the Access_Gate
policy, the ``tz`` parameter and the per-user write limit, and map :class:`LearningError`
subclasses to responses (``status``, ``code``, ``body()``).

Access (Req 12.2-12.4, 15.5, 16.2)
    Course_Progress, completions and events exist only for courses in the caller's My learning
    list (:class:`~ddi_ai.learning.catalog.LearningCatalog`). A lesson that is not in the
    course's current lesson set, a course the caller cannot view, or a course the caller can
    only preview is answered with :class:`LessonUnavailable` (``404 lesson_unavailable``)
    and nothing is recorded.

Lesson completion (Req 15.1-15.8, 17.3)
    :meth:`LearningService.complete_lesson` hands the current lesson set and the caller's zone
    to the store's one-transaction completion (:mod:`ddi_ai.learning.store`). A repeated call
    returns ``created=false`` with the original time.

Stats (Req 10.1-10.4, 10.8, 10.10)
    Learning_Days, the Learning_Streak and the ISO-week day count come from the pure
    functions of :mod:`ddi_ai.learning.progress` in the reported IANA zone (UTC when empty or
    unknown). ``courses_total`` counts the My learning list (the "In progress" and
    "Completed" tabs together) and ``courses_completed`` the courses at 100 %. Without a saved
    Weekly_Goal the goal is 7; without a saved Milestone_Text the Org-resolved
    ``milestone_default`` is shown (``milestone_source`` ``default``). When the stored text
    cannot be decrypted the default is shown with ``milestone_source`` ``unavailable``.

Ordering (Req 9.5, 12.11)
    Courses with a Learning_Event first, by the latest event time, newest first; the rest by
    ``title.casefold()`` ascending; ties by slug.

Certificates (Req 17.1-17.3, 17.6, decisions e and q)
    One per course of the My learning list at 100 %, ordered by completion date (newest first)
    and then by title ignoring case. The date is the one stored when a Lesson_Completion first
    reached 100 %. A course at 100 % without a stored date (lessons were removed) gets, once,
    the date of its latest current-lesson completion in the caller's zone. Branding is the
    Org-resolved ``product_name``, ``wordmark_dot`` and ``tagline``, never an override.

Goals (Req 10.5-10.7, 10.11)
    Weekly_Goal: a whole number from 1 to 7. Milestone_Text: trimmed and NFC-normalised,
    1 to 120 code points, no control characters (U+0000-U+001F, U+007F-U+009F). Any invalid
    field rejects the whole submission (:class:`LearningInvalid`, 422) and nothing changes.
    The text is encrypted with the platform Envelope under the ``profile`` data key with AAD
    ``learner_goals.milestone_text_ct.<user_id>``; if the key cannot be used the save is
    refused with :class:`ProfileDataUnavailable` (``503 profile_data_unavailable``) and
    nothing is stored.

Search (Req 19.1-19.3, 19.6, task 5.7)
    :meth:`LearningService.search_courses` runs the pure :func:`ddi_ai.learning.search.search`
    over the caller's My learning list (cards with progress) and the published Catalogue
    (public summaries), with the configured result cap and query cut.

Store or storage failures become :class:`LearningUnavailable` (``503 learning_unavailable``);
no partial write is reported as success.
"""

from __future__ import annotations

import logging
import unicodedata
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from ddi_ai.access.model import Subject
from ddi_ai.learning.catalog import LearningCatalog, LearningCourse, is_course_slug, is_lesson_id
from ddi_ai.learning.progress import (
    DEFAULT_WEEKLY_GOAL,
    MAX_WEEKLY_GOAL,
    MIN_WEEKLY_GOAL,
    course_progress,
    learning_days,
    learning_streak,
    local_date,
    resolve_zone,
    week_days,
)
from ddi_ai.learning.search import (
    DEFAULT_MAX_QUERY_CHARS,
    DEFAULT_MAX_RESULTS,
    SearchCourse,
    prepare_query,
    search,
)
from ddi_ai.learning.store import (
    EVENT_LAB_PASSED,
    EVENT_QUIZ_SUBMITTED,
    UNCHANGED,
    GoalsRecord,
    LearningStore,
)
from ddi_ai.security.crypto import aad

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.accounts.display_name import DisplayNameStore
    from ddi_ai.security.crypto import Envelope

__all__ = [
    "CLIENT_EVENT_KINDS",
    "GOAL_MESSAGE",
    "MAX_MILESTONE_CODE_POINTS",
    "MILESTONE_MESSAGES",
    "PROFILE_CATEGORY",
    "RULE_CONTROL_CHARS",
    "RULE_NOT_WHOLE_NUMBER",
    "RULE_OUT_OF_RANGE",
    "RULE_TOO_LONG",
    "RULE_TOO_SHORT",
    "CourseNotFound",
    "FieldProblem",
    "LearningBranding",
    "LearningError",
    "LearningInvalid",
    "LearningService",
    "LearningUnavailable",
    "LessonUnavailable",
    "ProfileDataUnavailable",
    "course_order_key",
    "milestone_aad",
    "milestone_text_problem",
    "normalise_milestone_text",
    "order_courses",
    "weekly_goal_problem",
]

logger = logging.getLogger(__name__)

PROFILE_CATEGORY = "profile"  # Envelope data key (same as users.display_name_ct)
MAX_MILESTONE_CODE_POINTS = 120
CLIENT_EVENT_KINDS: tuple[str, ...] = (EVENT_LAB_PASSED, EVENT_QUIZ_SUBMITTED)  # Req 15.3, decision r

MILESTONE_SOURCE_USER = "user"
MILESTONE_SOURCE_DEFAULT = "default"
MILESTONE_SOURCE_UNAVAILABLE = "unavailable"

RULE_TOO_SHORT = "too_short"
RULE_TOO_LONG = "too_long"
RULE_CONTROL_CHARS = "control_characters"
RULE_NOT_WHOLE_NUMBER = "not_whole_number"
RULE_OUT_OF_RANGE = "out_of_range"
RULE_ALLOWED_VALUES = "allowed_values"

GOAL_MESSAGE = f"The goal must be a whole number from {MIN_WEEKLY_GOAL} to {MAX_WEEKLY_GOAL}."
MILESTONE_MESSAGES = {
    RULE_TOO_SHORT: "Enter a milestone.",
    RULE_TOO_LONG: f"The milestone must be at most {MAX_MILESTONE_CODE_POINTS} characters.",
    RULE_CONTROL_CHARS: "The milestone must not contain control characters.",
}

Clock = Callable[[], datetime]
T = TypeVar("T")


def _utc_now() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


class LearningError(Exception):
    """Base class; ``status`` and ``code`` are what the route answers."""

    status = 400
    code = "learning_error"
    message = "The request could not be processed."

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.message)

    def body(self) -> dict[str, Any]:
        return {"error": self.code, "message": str(self)}


class LessonUnavailable(LearningError):
    """No such lesson in the course, or a course the caller cannot view (Req 15.5)."""

    status = 404
    code = "lesson_unavailable"
    message = "This lesson is not available."


class CourseNotFound(LearningError):
    """The course is not visible to the caller (same body whether or not it exists)."""

    status = 404
    code = "not_found"
    message = "Course not found."


@dataclass(frozen=True, slots=True)
class FieldProblem:
    name: str
    rule: str
    message: str


class LearningInvalid(LearningError):
    """422 ``invalid_input``; ``problems`` names every failing field and rule."""

    status = 422
    code = "invalid_input"

    def __init__(self, problems: Iterable[FieldProblem]) -> None:
        self.problems = tuple(problems)
        super().__init__(" ".join(p.message for p in self.problems) or "Invalid input.")

    def body(self) -> dict[str, Any]:
        return {
            "error": self.code,
            "message": str(self),
            "fields": [{"name": p.name, "rule": p.rule} for p in self.problems],
        }


class LearningUnavailable(LearningError):
    status = 503
    code = "learning_unavailable"
    message = "Learning records are temporarily unavailable. Try again shortly."


class ProfileDataUnavailable(LearningError):
    """The profile data key (Milestone_Text, Display_Name) cannot be used; nothing was saved."""

    status = 503
    code = "profile_data_unavailable"
    message = "Your profile is temporarily unavailable. Try again shortly."


# --------------------------------------------------------------------------- #
# Pure rules
# --------------------------------------------------------------------------- #


def _is_control(ch: str) -> bool:
    cp = ord(ch)
    return cp <= 0x1F or 0x7F <= cp <= 0x9F


def normalise_milestone_text(raw: str) -> str:
    """Trimmed, NFC-normalised text (trimmed again: normalisation can expose whitespace)."""
    return unicodedata.normalize("NFC", raw.strip()).strip()


def milestone_text_problem(raw: object) -> str | None:
    """The rule ``raw`` breaks (``too_short``, ``too_long``, ``control_characters``) or ``None``."""
    if not isinstance(raw, str):
        return RULE_TOO_SHORT
    value = normalise_milestone_text(raw)
    if not value:
        return RULE_TOO_SHORT
    if any(_is_control(ch) for ch in value):
        return RULE_CONTROL_CHARS
    if len(value) > MAX_MILESTONE_CODE_POINTS:
        return RULE_TOO_LONG
    return None


def weekly_goal_problem(value: object) -> str | None:
    """``not_whole_number`` (anything but an integer, booleans included), ``out_of_range`` or ``None``."""
    if isinstance(value, bool) or not isinstance(value, int):
        return RULE_NOT_WHOLE_NUMBER
    if not MIN_WEEKLY_GOAL <= value <= MAX_WEEKLY_GOAL:
        return RULE_OUT_OF_RANGE
    return None


def milestone_aad(user_id: object) -> bytes:
    """``learner_goals.milestone_text_ct.<user_id>``: a ciphertext copied to another row does not decrypt."""
    return aad("learner_goals", "milestone_text_ct", uuid.UUID(str(user_id)))


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def course_order_key(slug: str, title: str, last_event_at: datetime | None) -> tuple[int, float, str, str]:
    """Sort key of Req 9.5 and 12.11 (see the module docstring)."""
    if last_event_at is not None:
        return (0, -_aware(last_event_at).timestamp(), title.casefold(), slug)
    return (1, 0.0, title.casefold(), slug)


def order_courses(courses: Iterable[LearningCourse], last_events: Mapping[str, datetime]) -> list[LearningCourse]:
    """The My learning order: latest Learning_Event first, then title A to Z ignoring case."""
    return sorted(courses, key=lambda c: course_order_key(c.slug, c.title, last_events.get(c.slug)))


def _iso(value: datetime | date | None) -> str | None:
    return None if value is None else value.isoformat()


# --------------------------------------------------------------------------- #
# Collaborators
# --------------------------------------------------------------------------- #


class LearningBranding(Protocol):
    """What the service needs from :class:`ddi_ai.branding.service.BrandingService`."""

    async def org_names(self) -> Any:
        """Has ``product_name``, ``wordmark_dot`` and ``tagline`` (Org-resolved)."""
        ...

    async def milestone_default(self) -> str: ...


# --------------------------------------------------------------------------- #
# Service
# --------------------------------------------------------------------------- #


class LearningService:
    """Learning records over a :class:`LearningStore` and a :class:`LearningCatalog`.

    ``envelope`` needs the ``profile`` data key for Milestone_Text; ``display_names`` is the
    Display_Name store used on Certificates.
    """

    def __init__(
        self,
        store: LearningStore,
        catalog: LearningCatalog,
        envelope: Envelope | None,
        *,
        branding: LearningBranding,
        display_names: DisplayNameStore | None = None,
        clock: Clock = _utc_now,
    ) -> None:
        self.store = store
        self.catalog = catalog
        self.envelope = envelope
        self.branding = branding
        self.display_names = display_names
        self.clock = clock

    # ------------------------------------------------------------- helpers

    def _now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return value

    @staticmethod
    def _user(subject: Subject) -> str:
        try:
            return str(uuid.UUID(str(subject.user_id)))
        except (TypeError, ValueError, AttributeError):
            raise ValueError("a signed-in platform account is required") from None

    @staticmethod
    async def _guard(awaitable: Awaitable[T]) -> T:
        """Store and storage failures become :class:`LearningUnavailable`."""
        try:
            return await awaitable
        except LearningError:
            raise
        except Exception as exc:  # noqa: BLE001 - never a stack trace or partial result
            logger.error("learning records unavailable (%s)", type(exc).__name__)
            raise LearningUnavailable() from None

    async def _my_learning(self, subject: Subject) -> list[LearningCourse]:
        return await self._guard(self.catalog.my_learning(subject, self._now()))

    async def _course(self, subject: Subject, slug: str) -> LearningCourse | None:
        if not is_course_slug(slug):
            return None
        return await self._guard(self.catalog.course(subject, slug, self._now()))

    async def _milestone(self, user_id: str, goals: GoalsRecord) -> tuple[str, str]:
        if goals.milestone_text_ct is not None:
            if self.envelope is not None:
                try:
                    text = self.envelope.decrypt_text(PROFILE_CATEGORY, goals.milestone_text_ct, milestone_aad(user_id))
                    return text, MILESTONE_SOURCE_USER
                except Exception as exc:  # noqa: BLE001 - DecryptionError, key missing: show the default
                    logger.error("milestone text not readable (%s)", type(exc).__name__)
            else:
                logger.error("milestone text not readable (no envelope)")
            source = MILESTONE_SOURCE_UNAVAILABLE
        else:
            source = MILESTONE_SOURCE_DEFAULT
        default = await self._guard(self.branding.milestone_default())
        return default, source

    # ------------------------------------------------------------- writes

    async def complete_lesson(self, subject: Subject, slug: str, lesson_id: str, tz: object = None) -> dict[str, Any]:
        """Record a Lesson_Completion (Req 15.1, 15.2, 15.4); ``lesson_unavailable`` otherwise (Req 15.5)."""
        uid = self._user(subject)
        if not is_course_slug(slug) or not is_lesson_id(lesson_id):
            raise LessonUnavailable()
        course = await self._course(subject, slug)
        if course is None or lesson_id not in course.facts.lesson_set:
            raise LessonUnavailable()
        outcome = await self._guard(
            self.store.complete_lesson(
                uid, slug, lesson_id, current_lessons=course.lesson_ids, zone=resolve_zone(tz)
            )
        )
        return {
            "completed_at": _iso(outcome.completed_at),
            "created": outcome.created,
            "progress": outcome.progress,
            "completed_on": _iso(outcome.completed_on),
        }

    async def record_event(
        self,
        subject: Subject,
        slug: str,
        kind: str,
        *,
        lesson_id: str | None = None,
        season: int | None = None,
    ) -> dict[str, Any]:
        """Record a lab pass or quiz submission at the server time (Req 15.3, decision r)."""
        uid = self._user(subject)
        if kind not in CLIENT_EVENT_KINDS:
            raise LearningInvalid(
                [FieldProblem("kind", RULE_ALLOWED_VALUES, "kind must be lab_passed or quiz_submitted.")]
            )
        if season is not None and (isinstance(season, bool) or not isinstance(season, int)):
            raise LessonUnavailable()
        if lesson_id is not None and not is_lesson_id(lesson_id):
            raise LessonUnavailable()
        course = await self._course(subject, slug)
        if course is None:
            raise LessonUnavailable()
        facts = course.facts
        if lesson_id is not None and lesson_id not in facts.lesson_set:
            raise LessonUnavailable()
        if kind == EVENT_LAB_PASSED:
            if lesson_id is None or not facts.has_lab(lesson_id):
                raise LessonUnavailable()
            season = facts.season_of(lesson_id)
        else:
            lesson_season = facts.season_of(lesson_id) if lesson_id is not None else None
            if season is None:
                season = lesson_season
            if season is None or (lesson_season is not None and lesson_season != season) or not facts.has_quiz(season):
                raise LessonUnavailable()
        at = await self._guard(self.store.record_event(uid, slug, kind, lesson_id=lesson_id, season=season))
        return {"occurred_at": _iso(at)}

    async def save(self, subject: Subject, slug: str) -> dict[str, bool]:
        """Add a visible course to the Saved_List (idempotent, Req 12.7, 12.8)."""
        uid = self._user(subject)
        if not is_course_slug(slug) or not await self._guard(self.catalog.visible(subject, slug, self._now())):
            raise CourseNotFound()
        await self._guard(self.store.save(uid, slug))
        return {"saved": True}

    async def unsave(self, subject: Subject, slug: str) -> dict[str, bool]:
        """Remove a course from the Saved_List (idempotent, Req 12.7, 12.8)."""
        uid = self._user(subject)
        if not is_course_slug(slug):
            raise CourseNotFound()
        await self._guard(self.store.unsave(uid, slug))
        return {"saved": False}

    async def set_goals(
        self, subject: Subject, *, weekly_goal: Any = UNCHANGED, milestone_text: Any = UNCHANGED
    ) -> dict[str, Any]:
        """Save the Weekly_Goal and/or Milestone_Text; any invalid field changes nothing (Req 10.5-10.7, 10.11)."""
        uid = self._user(subject)
        problems: list[FieldProblem] = []
        if weekly_goal is not UNCHANGED:
            rule = weekly_goal_problem(weekly_goal)
            if rule is not None:
                problems.append(FieldProblem("weekly_goal", rule, GOAL_MESSAGE))
        if milestone_text is not UNCHANGED:
            rule = milestone_text_problem(milestone_text)
            if rule is not None:
                problems.append(FieldProblem("milestone_text", rule, MILESTONE_MESSAGES[rule]))
        if problems:
            raise LearningInvalid(problems)

        ciphertext: Any = UNCHANGED
        text: str | None = None
        if milestone_text is not UNCHANGED:
            text = normalise_milestone_text(milestone_text)
            if self.envelope is None:
                logger.error("milestone text not saved (no envelope)")
                raise ProfileDataUnavailable()
            try:
                ciphertext = self.envelope.encrypt(PROFILE_CATEGORY, text, milestone_aad(uid))
            except Exception as exc:  # noqa: BLE001 - KeyUnavailableError and anything else: nothing stored
                logger.error("milestone text not saved (%s)", type(exc).__name__)
                raise ProfileDataUnavailable() from None

        row = await self._guard(self.store.set_goals(uid, weekly_goal=weekly_goal, milestone_text_ct=ciphertext))
        if text is None:
            text, _source = await self._milestone(uid, row)
        return {
            "weekly_goal": row.weekly_goal if row.weekly_goal is not None else DEFAULT_WEEKLY_GOAL,
            "milestone_text": text,
        }

    # ------------------------------------------------------------- reads

    async def _progress_view(
        self, subject: Subject
    ) -> tuple[list[LearningCourse], dict[str, dict[str, datetime]], dict[str, int]]:
        uid = self._user(subject)
        courses = await self._my_learning(subject)
        done = await self._guard(self.store.completions(uid))
        progress = {c.slug: course_progress(done.get(c.slug, {}), c.lesson_ids) for c in courses}
        return courses, done, progress

    async def stats(self, subject: Subject, tz: object = None) -> dict[str, Any]:
        """``{streak, courses_total, courses_completed, week:{days, goal, milestone_text, milestone_source}}``."""
        uid = self._user(subject)
        zone = resolve_zone(tz)
        today = self._now().astimezone(zone).date()
        courses, _done, progress = await self._progress_view(subject)
        days = learning_days(await self._guard(self.store.event_times(uid)), zone)
        goals = await self._guard(self.store.goals(uid))
        text, source = await self._milestone(uid, goals)
        return {
            "streak": learning_streak(days, today),
            "courses_total": len(courses),
            "courses_completed": sum(1 for c in courses if progress[c.slug] == 100),
            "week": {
                "days": week_days(days, today),
                "goal": goals.weekly_goal if goals.weekly_goal is not None else DEFAULT_WEEKLY_GOAL,
                "milestone_text": text,
                "milestone_source": source,
            },
        }

    async def courses(self, subject: Subject, tz: object = None) -> dict[str, Any]:
        """The My learning list with card fields, progress, latest event and saved state, in order."""
        uid = self._user(subject)
        courses, _done, progress = await self._progress_view(subject)
        last = await self._guard(self.store.last_events(uid))
        saved = await self._guard(self.store.saved(uid))
        dates = await self._guard(self.store.course_completions(uid))
        items = []
        for course in order_courses(courses, last):
            items.append(
                {
                    **course.card(),
                    "progress": progress[course.slug],
                    "last_event_at": _iso(last.get(course.slug)),
                    "saved": course.slug in saved,
                    "completed_on": _iso(dates.get(course.slug)) if progress[course.slug] == 100 else None,
                }
            )
        return {"courses": items}

    async def course(self, subject: Subject, slug: str, tz: object = None) -> dict[str, Any]:
        """``{progress, completed_lesson_ids, saved, completed_on}`` of one course (Req 13, 14.8)."""
        uid = self._user(subject)
        course = await self._course(subject, slug)
        if course is None:
            raise CourseNotFound()
        done = (await self._guard(self.store.completions(uid))).get(slug, {})
        progress = course_progress(done, course.lesson_ids)
        saved = await self._guard(self.store.saved(uid))
        dates = await self._guard(self.store.course_completions(uid))
        return {
            "progress": progress,
            "completed_lesson_ids": [lid for lid in course.lesson_ids if lid in done],
            "saved": slug in saved,
            "completed_on": _iso(dates.get(slug)) if progress == 100 else None,
        }

    async def _catalogue_courses(self, saved: frozenset[str] | set[str]) -> list[SearchCourse]:
        """Published Catalogue courses as search candidates, with their public summary fields."""
        catalogue = self.catalog.catalogue
        if catalogue is None:
            return []
        from ddi_ai.billing.catalogue import public_summary

        plans = catalogue.plans_by_slug
        out: list[SearchCourse] = []
        for entry in await catalogue.listed():  # listed = published, for sale, valid Plan (Req 19.6)
            plan = plans.get(entry.slug)
            if plan is None:
                continue
            doc = entry.course.course_json
            program = doc.get("program_name") if isinstance(doc, Mapping) else None
            out.append(
                SearchCourse(
                    slug=entry.slug,
                    title=entry.course.title,
                    program_name=program if isinstance(program, str) else "",
                    published=True,
                    extra={**public_summary(entry, plan), "saved": entry.slug in saved},
                )
            )
        return out

    async def search_courses(
        self,
        subject: Subject,
        raw_query: str,
        *,
        max_results: int = DEFAULT_MAX_RESULTS,
        max_query_chars: int = DEFAULT_MAX_QUERY_CHARS,
    ) -> dict[str, Any]:
        """``{query, mine, catalogue}`` for the header Search_Box (Req 19.1-19.3, 19.6).

        ``mine`` items are My learning cards with ``progress`` and ``saved``; ``catalogue`` items
        are the public Catalogue summary (Plan id and price for the purchase prompt) and
        ``saved``. Only the caller's My learning list and published Catalogue courses are
        searched, so no unpublished course or other user's custom course is returned.
        """
        query = prepare_query(raw_query if isinstance(raw_query, str) else "", max_query_chars)
        if not query:
            return {"query": query, "mine": [], "catalogue": []}
        uid = self._user(subject)
        courses, _done, progress = await self._progress_view(subject)
        saved = await self._guard(self.store.saved(uid))
        mine = [
            SearchCourse(
                slug=c.slug,
                title=c.title,
                program_name=c.program_name,
                published=True,
                extra={**c.card(), "progress": progress[c.slug], "saved": c.slug in saved},
            )
            for c in courses
        ]
        catalogue = await self._guard(self._catalogue_courses(saved))
        result = search(query, mine, catalogue, max_results=max_results, max_query_chars=max_query_chars)
        return {
            "query": result.query,
            "mine": [dict(c.extra) for c in result.mine],
            "catalogue": [dict(c.extra) for c in result.catalogue],
        }

    async def certificates(self, subject: Subject, tz: object = None) -> dict[str, Any]:
        """Certificates of the courses at 100 % with Org-resolved branding and the Display_Name (Req 17)."""
        uid = self._user(subject)
        zone = resolve_zone(tz)
        courses, done, progress = await self._progress_view(subject)
        dates = await self._guard(self.store.course_completions(uid))
        certificates: list[tuple[date, LearningCourse]] = []
        for course in courses:
            if progress[course.slug] != 100:
                continue  # Req 17.6: hidden while lessons are missing
            day = dates.get(course.slug)
            if day is None:  # decision q: reached 100 % by lesson removal
                times = [t for lid, t in done.get(course.slug, {}).items() if lid in course.facts.lesson_set]
                if not times:
                    continue
                latest = max(_aware(t) for t in times)
                day = await self._guard(self.store.record_course_completion(uid, course.slug, local_date(latest, zone)))
            certificates.append((day, course))
        certificates.sort(key=lambda pair: (-pair[0].toordinal(), pair[1].title.casefold(), pair[1].slug))

        names = await self._guard(self.branding.org_names())
        if self.display_names is None:
            logger.error("no display name store: certificates unavailable")
            raise ProfileDataUnavailable()
        try:
            record = await self.display_names.get(uid)
        except Exception as exc:  # noqa: BLE001 - DisplayNameUnavailable, LookupError
            logger.error("display name not readable (%s)", type(exc).__name__)
            raise ProfileDataUnavailable() from None
        return {
            "branding": {
                "product_name": names.product_name,
                "wordmark_dot": names.wordmark_dot,
                "tagline": names.tagline,
            },
            "certificates": [
                {"course_slug": c.slug, "title": c.title, "completed_on": d.isoformat()} for d, c in certificates
            ],
            "display_name": record.display_name,
        }
