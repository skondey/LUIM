"""Server-side practice-exam routes.

The route owns the learner-facing boundary for practice exams. Question banks are
read only on the server, open runs expose learner projections, and a submission
releases review data only for the questions in that run.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from typing import Annotated, Any

from annotated_types import Len
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ddi_ai.access.gate import require
from ddi_ai.access.model import Subject
from ddi_ai.agents.assessment_designer import load_question_bank, question_bank_key
from ddi_ai.api.deps import get_config, get_state_manager, get_storage
from ddi_ai.api.routers.access import COURSE_VIEW
from ddi_ai.api.routers.courses import course_current_run, course_key, safe_slug
from ddi_ai.api.routers.learning import user_write_limit
from ddi_ai.assessment.exam import ExamPoolTooSmall, draw_first_attempt, draw_repeat, exam_pool, exam_seed, pass_result, score_exam
from ddi_ai.assessment.exam_store import ExamRunConflict, ExamRunRecord, ExamStore, InMemoryExamStore, NewExamRun, SqlExamStore
from ddi_ai.assessment.learner_view import learner_question, revealed_question
from ddi_ai.assessment.models import Question, QuestionBank
from ddi_ai.assessment.quiz_generator import QuestionResult
from ddi_ai.config.schema import AppConfig
from ddi_ai.models.base import utc_now
from ddi_ai.models.course import Course
from ddi_ai.orchestrator.stages import certification_enabled
from ddi_ai.orchestrator.state_manager import StateManager, StateStoreError
from ddi_ai.security.errors import ApiError
from ddi_ai.security.validation import StrictModel, bounded_list, bounded_str
from ddi_ai.storage.files import FileStorage, StorageError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/courses", tags=["practice exam"])
NO_STORE = {"Cache-Control": "no-store"}
EXAM_STORE_STATE_ATTR = "exam_store"
EXAM_UNAVAILABLE = "exam_unavailable"
SLUG_MAX_CHARS = 255
RUN_ID_MAX_CHARS = 64
MAX_ANSWERS = 200
MAX_ANSWER_CHARS = 1000

QuestionKey = bounded_str(MAX_ANSWER_CHARS, min_length=1)
AnswerText = bounded_str(MAX_ANSWER_CHARS)
AnswerValue = AnswerText | bounded_list(AnswerText, max_items=MAX_ANSWERS)
AnswerMap = Annotated[dict[QuestionKey, AnswerValue], Len(0, MAX_ANSWERS)]
Slug = bounded_str(SLUG_MAX_CHARS, min_length=1)
RunId = bounded_str(RUN_ID_MAX_CHARS, min_length=1)

# One Gate dependency is shared by the policy and the write limiter. This keeps
# access and rate-limit checks on the same caller and avoids a second Gate call.
course_view = require(COURSE_VIEW)
course_view_write_limit = user_write_limit(course_view)

CONFLICT_MESSAGES: dict[str, str] = {
    "exam_pool_too_small": "There are not enough questions for this practice exam.",
    "exam_bank_changed": "The questions of this practice exam have changed. The exam can no longer be taken.",
    "exam_already_submitted": "This practice exam was already submitted.",
    "exam_run_void": "This practice exam can no longer be taken.",
}


class PracticeExamSubmissionBody(StrictModel):
    """Learner answers, capped at 200 question entries and 1000 characters per value."""

    answers: AnswerMap


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Not found.", headers=NO_STORE)


def _conflict(code: str) -> ApiError:
    return ApiError(409, code, CONFLICT_MESSAGES[code], headers=NO_STORE)


def _unavailable() -> ApiError:
    return ApiError(503, EXAM_UNAVAILABLE, "The practice exam is unavailable right now.", headers=NO_STORE)


def _store_unavailable(operation: str, exc: BaseException) -> ApiError:
    logger.warning("practice exam %s failed (%s)", operation, type(exc).__name__)
    return _unavailable()


# --------------------------------------------------------------------------- banks and stores


def get_exam_store(request: Request) -> ExamStore:
    """Use a test/application-provided store, otherwise SQL or the DB-less store."""

    store = getattr(request.app.state, EXAM_STORE_STATE_ATTR, None)
    if store is None:
        store = _default_exam_store()
        setattr(request.app.state, EXAM_STORE_STATE_ATTR, store)
    return store


def _default_exam_store() -> ExamStore:
    from ddi_ai.config.settings import get_settings

    if get_settings().database_url.strip():
        return SqlExamStore()
    logger.warning("no database URL configured; practice exam runs are kept in memory")
    return InMemoryExamStore()


def _read_banks(storage: FileStorage, slug: str) -> list[QuestionBank]:
    """Read Season_Banks server-side and never return their raw documents."""

    try:
        key = course_key(slug)
        if not storage.exists(key):
            return []
        course = Course.from_json(storage.read_bytes(key))
        banks: list[QuestionBank] = []
        for season in course.seasons:
            bank_key = question_bank_key(slug, season.id)
            if storage.exists(bank_key):
                banks.append(load_question_bank(storage, slug, season.id))
        return banks
    except (StorageError, OSError, ValueError) as exc:
        logger.warning("practice exam banks unavailable (%s)", type(exc).__name__)
        raise _unavailable() from None


async def _history(store: ExamStore, uid: str, slug: str) -> tuple[ExamRunRecord | None, set[str]]:
    """Return the latest run and all seen ids, using either store history API."""

    previous_run = getattr(store, "previous_run", None)
    seen_question_ids = getattr(store, "seen_question_ids", None)
    if callable(previous_run) and callable(seen_question_ids):
        previous = await previous_run(uid, slug)
        seen = set(await seen_question_ids(uid, slug))
        return previous, seen

    # Compatibility with the task-5 store implementation in this checkout.
    runs_for_course = getattr(store, "runs_for_course", None)
    if not callable(runs_for_course):
        raise _unavailable()
    runs = await runs_for_course(uid, slug)
    previous = max(runs, key=lambda run: (run.started_at, run.id), default=None)
    seen = {question_id for run in runs for question_id in run.question_ids}
    return previous, seen


async def _mark_void(store: ExamStore, uid: str, run_id: str) -> None:
    try:
        await store.void(uid, run_id)
    except Exception as exc:  # noqa: BLE001 - preserve the bank-change response
        logger.warning("could not void changed practice exam run (%s)", type(exc).__name__)


# --------------------------------------------------------------------------- views


def _open_body(run: ExamRunRecord, questions: Sequence[Question]) -> dict[str, Any]:
    return {
        "run_id": run.id,
        "status": run.status,
        "question_count": run.count,
        "pass_mark": run.pass_mark,
        "questions": [learner_question(question) for question in questions],
    }


def _void_body(run: ExamRunRecord) -> dict[str, Any]:
    return {"run_id": run.id, "status": "void"}


def _review_entry(question: Question) -> dict[str, Any]:
    """Return review data without a rubric and only after submission."""

    reveal = revealed_question(question)
    if "correct_option_ids" in reveal:
        correct: list[str] | None = list(reveal["correct_option_ids"])
    elif "correct_order" in reveal:
        correct = list(reveal["correct_order"])
    else:
        correct = None
    entry: dict[str, Any] = {
        "question_id": question.id,
        "correct_answer": correct,
        "explanation": question.explanation,
    }
    if question.type == "short_answer":
        entry["reference_answer"] = question.reference_answer
    return entry


def _stored_result(result: QuestionResult) -> dict[str, Any]:
    return {
        "question_id": result.question_id,
        "answered": result.answered,
        "correct": result.correct,
        "earned": result.earned,
        "points": result.points,
    }


def _graded_entry(question: Question, stored: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **_review_entry(question),
        "answered": stored["answered"],
        "correct": stored["correct"],
        "earned": stored["earned"],
        "points": stored["points"],
    }


def _submitted_body(run: ExamRunRecord, by_id: Mapping[str, Question]) -> dict[str, Any]:
    total = run.total or 0.0
    earned = run.earned or 0.0
    return {
        "run_id": run.id,
        "status": "submitted",
        "submitted_at": run.submitted_at.isoformat() if run.submitted_at else None,
        "earned": run.earned,
        "total": run.total,
        "score": earned / total if total else 0.0,
        "passed": run.passed,
        "pass_mark": run.pass_mark,
        "results": [_graded_entry(by_id[item["question_id"]], item) for item in run.results],
    }


def _run_pool(banks: Sequence[QuestionBank], run: ExamRunRecord) -> dict[str, Question] | None:
    by_id = {question.id: question for question in exam_pool(banks)}
    return None if any(question_id not in by_id for question_id in run.question_ids) else by_id


# --------------------------------------------------------------------------- routes


@router.post(
    "/{slug}/practice-exam/runs",
    status_code=201,
    dependencies=[Depends(course_view_write_limit)],
)
async def start_run(
    slug: Slug,
    subject: Subject = Depends(course_view),
    storage: FileStorage = Depends(get_storage),
    state_manager: StateManager = Depends(get_state_manager),
    config: AppConfig = Depends(get_config),
    store: ExamStore = Depends(get_exam_store),
) -> JSONResponse:
    """Create a fixed-size run, using first-attempt or repeat draw rules."""

    slug = safe_slug(slug)
    try:
        current = await run_in_threadpool(course_current_run, state_manager, slug)
    except StateStoreError as exc:
        logger.error("course current run unavailable (%s)", type(exc).__name__)
        raise HTTPException(503, "run store unavailable", headers=NO_STORE) from exc
    if current is None or not certification_enabled(current.params):
        raise _not_found()

    settings = config.execute.practice_exam
    count = settings.question_count
    uid = str(subject.user_id)
    banks = await run_in_threadpool(_read_banks, storage, slug)
    pool = exam_pool(banks)
    try:
        previous, seen = await _history(store, uid, slug)
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - do not expose store details
        raise _store_unavailable("history", exc) from None

    run_id = uuid.uuid4()
    seed = exam_seed(slug, str(run_id))
    try:
        if previous is None:
            questions = draw_first_attempt(pool, seed, count)
            kept: list[str] = []
            new = [question.id for question in questions]
            previous_id = None
        else:
            repeat = draw_repeat(pool, previous.question_ids, seen, seed, count)
            by_id = {question.id: question for question in pool}
            kept, new = repeat.kept_ids, repeat.new_ids
            questions = [by_id[question_id] for question_id in repeat.question_ids]
            previous_id = previous.id
    except ExamPoolTooSmall:
        raise _conflict("exam_pool_too_small") from None

    now = utc_now()
    try:
        run = await store.create(
            NewExamRun(
                id=run_id,
                user_id=uid,
                course_slug=slug,
                kept_question_ids=kept,
                new_question_ids=new,
                previous_run_id=previous_id,
                count=count,
                pass_mark=settings.pass_mark,
                started_at=now,
            )
        )
    except Exception as exc:  # noqa: BLE001 - no partial or internal store details
        raise _store_unavailable("create", exc) from None
    return JSONResponse(_open_body(run, questions), status_code=201, headers=dict(NO_STORE))


@router.get("/{slug}/practice-exam/runs/{run_id}")
async def reload_run(
    slug: Slug,
    run_id: RunId,
    subject: Subject = Depends(course_view),
    storage: FileStorage = Depends(get_storage),
    store: ExamStore = Depends(get_exam_store),
) -> JSONResponse:
    """Reload fixed questions, or return the stored submitted review."""

    slug = safe_slug(slug)
    uid = str(subject.user_id)
    try:
        run = await store.get(uid, run_id)
    except Exception as exc:  # noqa: BLE001
        raise _store_unavailable("reload", exc) from None
    if run is None or run.course_slug != slug:
        raise _not_found()
    if run.status == "void":
        return JSONResponse(_void_body(run), headers=dict(NO_STORE))
    try:
        banks = await run_in_threadpool(_read_banks, storage, slug)
    except ApiError:
        raise
    by_id = _run_pool(banks, run)
    if by_id is None:
        await _mark_void(store, uid, run.id)
        raise _conflict("exam_bank_changed")
    if run.status == "open":
        return JSONResponse(
            _open_body(run, [by_id[question_id] for question_id in run.question_ids]),
            headers=dict(NO_STORE),
        )
    if run.status == "submitted":
        return JSONResponse(_submitted_body(run, by_id), headers=dict(NO_STORE))
    # Any other status fails closed without releasing answer data.
    return JSONResponse(_void_body(run), headers=dict(NO_STORE))


@router.post(
    "/{slug}/practice-exam/runs/{run_id}/submission",
    dependencies=[Depends(course_view_write_limit)],
)
async def submit_run(
    slug: Slug,
    run_id: RunId,
    body: PracticeExamSubmissionBody,
    subject: Subject = Depends(course_view),
    storage: FileStorage = Depends(get_storage),
    store: ExamStore = Depends(get_exam_store),
) -> JSONResponse:
    """Score an open run once, at any time, then return its question reviews."""

    slug = safe_slug(slug)
    uid = str(subject.user_id)
    try:
        run = await store.get(uid, run_id)
    except Exception as exc:  # noqa: BLE001
        raise _store_unavailable("submission lookup", exc) from None
    if run is None or run.course_slug != slug:
        raise _not_found()
    if run.status == "submitted":
        raise _conflict("exam_already_submitted")
    if run.status != "open":
        raise _conflict("exam_run_void")

    try:
        banks = await run_in_threadpool(_read_banks, storage, slug)
    except ApiError:
        raise
    by_id = _run_pool(banks, run)
    if by_id is None:
        await _mark_void(store, uid, run.id)
        raise _conflict("exam_bank_changed")
    questions = [by_id[question_id] for question_id in run.question_ids]

    score = score_exam(questions, body.answers)
    passed = pass_result(score.earned, score.total, run.pass_mark)
    stored_results = [_stored_result(result) for result in score.results]
    try:
        saved = await store.submit(
            uid,
            run_id,
            earned=score.earned,
            total=score.total,
            passed=passed,
            results=stored_results,
        )
    except ExamRunConflict as exc:
        code = "exam_already_submitted" if exc.code == "exam_already_submitted" else "exam_run_void"
        raise _conflict(code) from None
    except Exception as exc:  # noqa: BLE001
        raise _store_unavailable("submission", exc) from None
    if saved is None:
        raise _not_found()

    return JSONResponse(
        {
            "run_id": saved.id,
            "status": "submitted",
            "submitted_at": saved.submitted_at.isoformat() if saved.submitted_at else None,
            "earned": score.earned,
            "total": score.total,
            "score": score.score,
            "passed": passed,
            "pass_mark": saved.pass_mark,
            "results": [
                _graded_entry(question, stored)
                for question, stored in zip(questions, stored_results, strict=True)
            ],
        },
        headers=dict(NO_STORE),
    )


__all__ = [
    "EXAM_STORE_STATE_ATTR",
    "EXAM_UNAVAILABLE",
    "MAX_ANSWERS",
    "MAX_ANSWER_CHARS",
    "PracticeExamSubmissionBody",
    "course_view",
    "course_view_write_limit",
    "get_exam_store",
    "reload_run",
    "router",
    "start_run",
    "submit_run",
]
