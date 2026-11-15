"""Learning records API (luim task 5.7; design Parts D and E; Req 9.5, 10, 12, 13, 14.8, 15, 17).

Routes
    ================================================================  ===========  =================================
    ``GET /api/learning/courses?tz=``                                 signed in    My learning list, ordered (9.5, 12)
    ``GET /api/learning/courses/{slug}?tz=``                          COURSE_VIEW  progress of one course (13, 14.8)
    ``PUT /api/learning/courses/{slug}/lessons/{lesson_id}/completion``  COURSE_VIEW  ``{tz}`` -> 200 (15.1-15.5)
    ``POST /api/learning/courses/{slug}/events``                      COURSE_VIEW  lab pass / quiz submit -> 201
    ``GET /api/learning/stats?tz=``                                   signed in    streak, counts, week (10)
    ``PATCH /api/learning/goals``                                     signed in    Weekly_Goal, Milestone_Text
    ``PUT`` / ``DELETE /api/learning/saved/{slug}``                   signed in    Saved_List, idempotent (12.7)
    ``GET /api/learning/certificates?tz=``                            signed in    Certificates (17)
    ================================================================  ===========  =================================

Access
    The per-course routes declare :data:`~ddi_ai.api.routers.access.COURSE_VIEW`: the
    Access_Gate requires an Entitlement for ``{slug}`` (402 with the Plan ref otherwise),
    with the Author and Admin role bypass. The others are
    :data:`~ddi_ai.api.policies.SIGNED_IN`. The user id always comes from the Gate's
    Subject; no route or body names a user (Req 15.5). A lesson outside the course's current
    lesson set, a missing lab or quiz, or a course the caller cannot view is ``404
    lesson_unavailable`` and nothing is recorded.

Time zone
    ``tz`` is the browser's IANA zone. An empty or unknown value means UTC (Req 10.2,
    :func:`ddi_ai.learning.progress.resolve_zone`); only its length is bounded here.

Limits
    State-changing routes are behind the existing CSRF middleware and the 1 MB body limit.
    Writes (completions, events, Saved_List changes, goals) share one per-user bucket of
    ``learning.write_rate_limit_per_minute`` per 60 s on the shared limiter
    (``app.state.auth_rate_limiter``), checked right after the Access_Gate and before the
    body is used: ``429 too_many_requests`` + ``Retry-After``. Bodies are
    :class:`~ddi_ai.security.validation.StrictModel` with bounded values.

Errors
    :class:`~ddi_ai.learning.service.LearningError` subclasses answer their own
    ``status`` and ``body()`` (``404 lesson_unavailable``, ``404 not_found``, ``422
    invalid_input`` with ``fields``, ``503 profile_data_unavailable``). Anything else, a
    failing limiter, and a missing ``app.state.learning_service`` (the test profile, where
    the SQL wiring does not run) answer ``503 learning_unavailable``. Every response has
    ``Cache-Control: no-store``.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from annotated_types import Ge, Le
from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Strict
from starlette.concurrency import run_in_threadpool

from ddi_ai.access.gate import require
from ddi_ai.access.model import Subject
from ddi_ai.api.deps import get_config
from ddi_ai.api.policies import SIGNED_IN
from ddi_ai.api.routers.access import COURSE_VIEW
from ddi_ai.api.routers.auth import get_auth_rate_limiter
from ddi_ai.config.schema import AppConfig
from ddi_ai.learning.catalog import LESSON_ID_MAX, SLUG_MAX
from ddi_ai.learning.service import LearningError, LearningService, LearningUnavailable
from ddi_ai.learning.store import UNCHANGED
from ddi_ai.security.errors import ApiError
from ddi_ai.security.ratelimit import RateLimiter, RateLimiterUnavailable
from ddi_ai.security.validation import StrictModel, bounded_str

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/learning", tags=["learning"])

LEARNING_SERVICE_STATE_ATTR = "learning_service"
NO_STORE = {"Cache-Control": "no-store"}
RATE_WINDOW_S = 60.0
WRITE_BUCKET = "learning:write:user:"

MAX_TZ_CHARS = 256  # longer than any IANA name; anything unknown resolves to UTC
MAX_MILESTONE_INPUT_CHARS = 480  # the 1-120 code point rule is checked after trim and NFC
GOAL_INPUT_BOUND = 2**31  # 1-7 is checked by the service, so its message names the rule
MAX_SEASON = 10_000

Slug = Annotated[str, Path(min_length=1, max_length=SLUG_MAX)]
LessonId = Annotated[str, Path(min_length=1, max_length=LESSON_ID_MAX)]
TimeZone = Annotated[str, Query(max_length=MAX_TZ_CHARS)]
# JSON integers only (no strings, floats or booleans), bounded for the OpenAPI check.
GoalValue = Annotated[int, Strict(), Ge(-GOAL_INPUT_BOUND), Le(GOAL_INPUT_BOUND)]
SeasonValue = Annotated[int, Strict(), Ge(0), Le(MAX_SEASON)]
TimeZoneText = bounded_str(MAX_TZ_CHARS)
LessonIdText = bounded_str(LESSON_ID_MAX, min_length=1)
MilestoneInput = bounded_str(MAX_MILESTONE_INPUT_CHARS)

# One dependency object per policy: FastAPI resolves it once per request, so the write
# limit below and the route share the same Subject and the Gate runs once.
signed_in = require(SIGNED_IN)
course_view = require(COURSE_VIEW)


# =================================================================== request models


class CompletionBody(StrictModel):
    """``{tz}``: the zone in which a completion that reaches 100 % is dated (Req 17.3)."""

    tz: TimeZoneText = ""


class EventBody(StrictModel):
    """``{kind, lesson_id?, season?}`` (Req 15.3, decision r)."""

    kind: Literal["lab_passed", "quiz_submitted"]
    lesson_id: LessonIdText | None = None
    season: SeasonValue | None = None


class GoalsBody(StrictModel):
    """``{weekly_goal?, milestone_text?}``: an absent field is unchanged; ``null`` is invalid."""

    weekly_goal: GoalValue | None = None
    milestone_text: MilestoneInput | None = None


# =================================================================== dependencies and helpers


def learning_service_from_state(state: Any) -> LearningService | None:
    service = getattr(state, LEARNING_SERVICE_STATE_ATTR, None)
    return service if isinstance(service, LearningService) else None


def _unavailable_error() -> ApiError:
    error = LearningUnavailable()
    return ApiError(error.status, error.code, str(error), headers=NO_STORE)


def get_learning_service(request: Request) -> LearningService:
    """``app.state.learning_service`` (SQL profiles; tests preset one), else 503."""
    service = learning_service_from_state(request.app.state)
    if service is None:
        logger.error("no learning service configured; refusing %s", request.url.path)
        raise _unavailable_error()
    return service


def user_write_limit(gate: Callable[..., Awaitable[Subject]]) -> Callable[..., Awaitable[None]]:
    """Per-user limit on learning writes at ``learning.write_rate_limit_per_minute`` per 60 s."""

    async def learning_write_limit(
        subject: Subject = Depends(gate),
        limiter: RateLimiter = Depends(get_auth_rate_limiter),
        config: AppConfig = Depends(get_config),
    ) -> None:
        key = f"{WRITE_BUCKET}{subject.user_id}"
        try:
            retry = await run_in_threadpool(
                limiter.hit, key, config.learning.write_rate_limit_per_minute, RATE_WINDOW_S
            )
        except RateLimiterUnavailable:
            logger.error("learning rate limiter unavailable; refusing request")
            raise _unavailable_error() from None
        if retry is None:
            return
        seconds = max(1, math.ceil(retry))
        raise ApiError(
            429,
            "too_many_requests",
            f"Too many requests. Try again in {seconds} second{'s' if seconds != 1 else ''}.",
            retry_after_s=seconds,
            headers={**NO_STORE, "Retry-After": str(seconds)},
        )

    return learning_write_limit


signed_in_write_limit = user_write_limit(signed_in)
course_view_write_limit = user_write_limit(course_view)


def failure_response(exc: BaseException, operation: str) -> JSONResponse:
    """The HTTP answer for a refused or failed learning operation. Nothing partial was saved."""
    if isinstance(exc, LearningError):
        if isinstance(exc, LearningUnavailable):
            logger.error("learning %s failed: records unavailable", operation)
        return JSONResponse(exc.body(), status_code=exc.status, headers=dict(NO_STORE))
    logger.error("learning %s failed (%s)", operation, type(exc).__name__)
    return JSONResponse(LearningUnavailable().body(), status_code=503, headers=dict(NO_STORE))


async def _respond(operation: str, call: Awaitable[Any], status_code: int = 200) -> JSONResponse:
    """Await ``call``; its result as no-store JSON, or its :func:`failure_response`."""
    try:
        result = await call
    except Exception as exc:  # noqa: BLE001 - every failure answers without a stack trace
        return failure_response(exc, operation)
    return JSONResponse(result, status_code=status_code, headers=dict(NO_STORE))


# =================================================================== reads


@router.get("/courses")
async def my_learning(
    tz: TimeZone = "",
    subject: Subject = Depends(signed_in),
    service: LearningService = Depends(get_learning_service),
) -> JSONResponse:
    """The My learning list with card fields, progress, latest event and saved state (Req 9.5, 12, 15.11)."""
    return await _respond("courses", service.courses(subject, tz))


@router.get("/courses/{slug}")
async def course_progress(
    slug: Slug,
    tz: TimeZone = "",
    subject: Subject = Depends(course_view),
    service: LearningService = Depends(get_learning_service),
) -> JSONResponse:
    """``{progress, completed_lesson_ids, saved, completed_on}`` of one course (Req 13, 14.8)."""
    return await _respond("course", service.course(subject, slug, tz))


@router.get("/stats")
async def learning_stats(
    tz: TimeZone = "",
    subject: Subject = Depends(signed_in),
    service: LearningService = Depends(get_learning_service),
) -> JSONResponse:
    """``{streak, courses_total, courses_completed, week}`` in the caller's zone (Req 10.1-10.4)."""
    return await _respond("stats", service.stats(subject, tz))


@router.get("/certificates")
async def certificates(
    tz: TimeZone = "",
    subject: Subject = Depends(signed_in),
    service: LearningService = Depends(get_learning_service),
) -> JSONResponse:
    """Certificates with Org-resolved branding and the Display_Name (Req 17)."""
    return await _respond("certificates", service.certificates(subject, tz))


# =================================================================== writes


@router.put(
    "/courses/{slug}/lessons/{lesson_id}/completion", dependencies=[Depends(course_view_write_limit)]
)
async def complete_lesson(
    slug: Slug,
    lesson_id: LessonId,
    body: CompletionBody | None = None,
    subject: Subject = Depends(course_view),
    service: LearningService = Depends(get_learning_service),
) -> JSONResponse:
    """Record a Lesson_Completion for the caller; repeated calls keep the first time (Req 15.1-15.5)."""
    tz = body.tz if body is not None else ""
    return await _respond("complete_lesson", service.complete_lesson(subject, slug, lesson_id, tz))


@router.post("/courses/{slug}/events", status_code=201, dependencies=[Depends(course_view_write_limit)])
async def record_event(
    slug: Slug,
    body: EventBody,
    subject: Subject = Depends(course_view),
    service: LearningService = Depends(get_learning_service),
) -> JSONResponse:
    """Record a lab pass or quiz submission at the server time (Req 15.3)."""
    call = service.record_event(subject, slug, body.kind, lesson_id=body.lesson_id, season=body.season)
    return await _respond("record_event", call, status_code=201)


@router.patch("/goals", dependencies=[Depends(signed_in_write_limit)])
async def set_goals(
    body: GoalsBody,
    subject: Subject = Depends(signed_in),
    service: LearningService = Depends(get_learning_service),
) -> JSONResponse:
    """Save the Weekly_Goal and/or Milestone_Text; any invalid field changes nothing (Req 10.5-10.7, 10.11)."""
    given = body.model_fields_set
    weekly_goal = body.weekly_goal if "weekly_goal" in given else UNCHANGED
    milestone_text = body.milestone_text if "milestone_text" in given else UNCHANGED
    return await _respond(
        "set_goals", service.set_goals(subject, weekly_goal=weekly_goal, milestone_text=milestone_text)
    )


@router.put("/saved/{slug}", dependencies=[Depends(signed_in_write_limit)])
async def save_course(
    slug: Slug,
    subject: Subject = Depends(signed_in),
    service: LearningService = Depends(get_learning_service),
) -> JSONResponse:
    """Add a visible course to the Saved_List (idempotent; 404 when not visible, Req 12.7, 12.8)."""
    return await _respond("save", service.save(subject, slug))


@router.delete("/saved/{slug}", dependencies=[Depends(signed_in_write_limit)])
async def unsave_course(
    slug: Slug,
    subject: Subject = Depends(signed_in),
    service: LearningService = Depends(get_learning_service),
) -> JSONResponse:
    """Remove a course from the Saved_List (idempotent, Req 12.7, 12.8)."""
    return await _respond("unsave", service.unsave(subject, slug))


__all__ = [
    "LEARNING_SERVICE_STATE_ATTR",
    "CompletionBody",
    "EventBody",
    "GoalsBody",
    "course_view",
    "failure_response",
    "get_learning_service",
    "learning_service_from_state",
    "router",
    "signed_in",
    "user_write_limit",
]
