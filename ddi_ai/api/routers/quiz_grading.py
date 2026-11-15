"""Quiz grading route (luim task 7.2; design Part 4; Req 13.1, 13.2, 13.6).

Route
    ==================================================================  ===========  ==========================
    ``POST /api/courses/{slug}/quizzes/{quiz_id}/submissions``          COURSE_VIEW  ``{answers}`` -> 200 QuizScore
    ==================================================================  ===========  ==========================

Grading
    The server reads ``courses/<slug>/quizzes/<quiz_id>.json`` and scores the answers with
    :func:`~ddi_ai.assessment.quiz_generator.score_quiz`. Each question's result also gets the
    correct answer(s) and the explanation, taken from
    :func:`~ddi_ai.assessment.learner_view.revealed_question`. A short-answer question also gets
    its reference answer as a one-item list. Every question of the quiz gets its answer, answered
    or not. The response never carries a rubric. Nothing is stored.

Access
    COURSE_VIEW (an Entitlement for ``{slug}``, with the Author and Admin role bypass) and the
    learning write limit (``learning.write_rate_limit_per_minute``, one per-user bucket). The
    route also takes COURSE_VIEW as a parameter, because the policy registry does not scan
    nested dependencies. Both share one ``require(COURSE_VIEW)`` object, so the Gate runs once.

Errors
    404 ``not_found`` with ``file not found`` for a missing quiz, the same body as other missing
    course files. 422 for a malformed slug, quiz id or answer map (see
    :class:`QuizSubmissionBody`). 503 ``quiz_unavailable`` when the file cannot be read or
    parsed. The log records only the exception type, never the file content, because parse
    errors quote the input values.

Every response has ``Cache-Control: no-store``.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from annotated_types import Len
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ddi_ai.access.gate import require
from ddi_ai.access.model import Subject
from ddi_ai.api.deps import get_storage
from ddi_ai.api.routers.access import COURSE_VIEW
from ddi_ai.api.routers.courses import safe_slug
from ddi_ai.api.routers.learning import user_write_limit
from ddi_ai.assessment.learner_view import revealed_question
from ddi_ai.assessment.models import AssessmentQuiz, Question
from ddi_ai.assessment.quiz_generator import load_quiz, quiz_key, score_quiz
from ddi_ai.security.errors import ApiError
from ddi_ai.security.validation import StrictModel, bounded_list, bounded_str
from ddi_ai.storage.files import FileStorage, StorageError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/courses", tags=["quizzes"])

NO_STORE = {"Cache-Control": "no-store"}
QUIZ_UNAVAILABLE = "quiz_unavailable"

SLUG_MAX_CHARS = 255  # the AssessmentQuiz course_slug bound
QUIZ_ID_MAX_CHARS = 64  # the models Identifier bound
QUIZ_ID_PATTERN = r"^[a-z0-9][a-z0-9._-]*$"
MAX_ANSWERS = 200
MAX_ANSWER_CHARS = 1000

# Answer values by question id: option ids (single and multiple choice), item order (ordering)
# or typed text (short answer). A list holds at most MAX_ANSWERS items, one per option or item.
QuestionKey = bounded_str(MAX_ANSWER_CHARS, min_length=1)
AnswerText = bounded_str(MAX_ANSWER_CHARS)
AnswerValue = AnswerText | bounded_list(AnswerText, max_items=MAX_ANSWERS)
AnswerMap = Annotated[dict[QuestionKey, AnswerValue], Len(0, MAX_ANSWERS)]

Slug = bounded_str(SLUG_MAX_CHARS, min_length=1)
QuizId = bounded_str(QUIZ_ID_MAX_CHARS, min_length=1, pattern=QUIZ_ID_PATTERN)

# One dependency object for the policy, shared by the route and the write limit.
course_view = require(COURSE_VIEW)
course_view_write_limit = user_write_limit(course_view)


# =================================================================== request model


class QuizSubmissionBody(StrictModel):
    """``{answers}``: the learner's responses by question id. Unknown fields are a 422."""

    answers: AnswerMap


# =================================================================== helpers


def _quiz_unavailable() -> ApiError:
    return ApiError(503, QUIZ_UNAVAILABLE, "The quiz is unavailable right now.", headers=NO_STORE)


def _read_quiz(storage: FileStorage, slug: str, quiz_id: str) -> AssessmentQuiz | None:
    """The stored quiz, or ``None`` when its file is missing.

    Raises a 503 ``quiz_unavailable`` error when the storage read fails or the file does not
    parse. The log names only the exception type: parse errors quote the input.
    """
    try:
        if not storage.exists(quiz_key(slug, quiz_id)):
            return None
        return load_quiz(storage, slug, quiz_id)
    except FileNotFoundError:
        return None
    except (StorageError, OSError, ValueError) as exc:
        logger.warning("quiz %s of course %s is unavailable (%s)", quiz_id, slug, type(exc).__name__)
        raise _quiz_unavailable() from None


def _correct_answer(question: Question, reveal: dict[str, Any]) -> list[str] | None:
    """The correct answer for one question, or ``None``.

    Choice questions give their correct option ids, ordering questions the correct order. A
    short-answer question gives its reference answer as a one-item list, or ``None`` when it has
    no reference answer. The rubric is never returned.
    """
    if "correct_option_ids" in reveal:
        return list(reveal["correct_option_ids"])
    if "correct_order" in reveal:
        return list(reveal["correct_order"])
    reference = question.reference_answer
    if question.type == "short_answer" and reference is not None and reference.strip():
        return [reference]
    return None


def _grade(quiz: AssessmentQuiz, answers: dict[str, Any]) -> dict[str, Any]:
    """The ``QuizScore`` JSON with each question's correct answer and explanation added.

    The results keep the order of ``quiz.questions``. The answer fields come from
    :func:`revealed_question`, and a short-answer reference answer comes from the question
    itself. The rubric is never copied.
    """
    score = score_quiz(quiz, answers)
    questions = {q.id: q for q in quiz.questions}
    reveals = {q.id: revealed_question(q) for q in quiz.questions}
    results = []
    for result in score.results:
        question = questions[result.question_id]
        reveal = reveals[result.question_id]
        results.append(
            {
                **result.model_dump(mode="json"),
                "correct_answer": _correct_answer(question, reveal),
                "explanation": reveal["explanation"],
            }
        )
    body = score.model_dump(mode="json", exclude={"results"})
    body["results"] = results
    return body


# =================================================================== route


@router.post(
    "/{slug}/quizzes/{quiz_id}/submissions",
    dependencies=[Depends(course_view_write_limit)],
)
async def submit_quiz(
    slug: Slug,
    quiz_id: QuizId,
    body: QuizSubmissionBody,
    _subject: Subject = Depends(course_view),
    storage: FileStorage = Depends(get_storage),
) -> JSONResponse:
    """Score a learner's quiz responses on the server and return the answers and explanations (Req 13.1, 13.2)."""
    slug = safe_slug(slug)
    quiz = await run_in_threadpool(_read_quiz, storage, slug, quiz_id)
    if quiz is None:
        # Same body as other missing course files, so the route does not confirm which quiz ids exist.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
    return JSONResponse(_grade(quiz, body.answers), headers=dict(NO_STORE))


__all__ = [
    "MAX_ANSWERS",
    "MAX_ANSWER_CHARS",
    "QUIZ_UNAVAILABLE",
    "QuizSubmissionBody",
    "course_view",
    "course_view_write_limit",
    "router",
    "submit_quiz",
]
