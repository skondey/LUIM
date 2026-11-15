"""Learner projection of assessment questions (task 4.3; Req 12.6, 12.11, 13.2, 13.3).

Three functions shape what a learner may see:

* :func:`learner_question` is the view before submission. It holds the prompt,
  the optional code and the options or ordering items. It has no answer fields
  and no learning outcome id.
* :func:`revealed_question` is the view after a timely submission. It adds the
  correct option ids (or the correct order) and the explanation. It never adds
  the rubric or the reference answer.
* :func:`strip_answer_fields` removes every Quiz_Answer_Fields key from a parsed
  JSON value. Non-Admin course file and course detail routes use it.

Every function here is pure and returns new objects. None of them changes its input.
"""

from __future__ import annotations

from typing import Any

from ddi_ai.assessment.models import CHOICE_TYPES, Question

# Quiz_Answer_Fields from the requirements glossary, plus ``answers``. In a course
# quiz question (``QuizQuestion.answers`` in ``ddi_ai.models.course``) that key holds the
# correct option(s) or the reference answer, so it is answer data too (Req 13.3).
# Removed at every depth of the value passed to :func:`strip_answer_fields`.
QUIZ_ANSWER_FIELDS: frozenset[str] = frozenset(
    {
        "correct_option_ids",
        "correct_option_id",
        "correct_ids",
        "correct_order",
        "rubric",
        "reference_answer",
        "explanation",
        "accepted_answers",
        "answers",
    }
)


def learner_question(question: Question) -> dict[str, Any]:
    """The pre-submission view of one question.

    Options and ordering items keep their stored order. The quiz generator already
    arranges that order, so it is the order the learner sees.
    """
    code = None
    if question.code is not None:
        code = {"code": question.code.code, "language": question.code.language}
    return {
        "id": question.id,
        "type": question.type,
        "select": question.select,
        "prompt": question.stem,
        "code": code,
        "options": [{"id": o.id, "text": o.text} for o in question.options],
    }


def revealed_question(question: Question) -> dict[str, Any]:
    """The post-submission view of one question: the learner view plus its answer.

    Call this only after a timely submission (Req 12.11, 13.1). Choice questions
    add ``correct_option_ids``, ordering questions add ``correct_order``, and every
    question adds ``explanation``. The rubric and the reference answer are never
    included.
    """
    data = learner_question(question)
    if question.type in CHOICE_TYPES:
        data["correct_option_ids"] = list(question.correct_option_ids)
    elif question.type == "ordering":
        data["correct_order"] = list(question.correct_order)
    data["explanation"] = question.explanation
    return data


def strip_answer_fields(value: Any) -> Any:
    """Return a copy of ``value`` with every Quiz_Answer_Fields key removed at any depth.

    Dicts and lists are rebuilt. Scalars are returned as they are. Other keys and
    values are kept. The function is idempotent, and it does not change its input.
    """
    if isinstance(value, dict):
        return {k: strip_answer_fields(v) for k, v in value.items() if k not in QUIZ_ANSWER_FIELDS}
    if isinstance(value, list):
        return [strip_answer_fields(v) for v in value]
    return value


__all__ = [
    "QUIZ_ANSWER_FIELDS",
    "learner_question",
    "revealed_question",
    "strip_answer_fields",
]
