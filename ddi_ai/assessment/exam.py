"""Practice exam logic: seed, pool, draws, scoring and pass result (task 4.1; Req 12, 15).

Every function here is pure. Callers pass the banks and the stored run state
in as arguments. Nothing in this module reads the time, a database or an
Answer_Bank file.

* First Exam_Run on a course: :func:`draw_first_attempt` orders the pool by the
  SHA-256 digest of the seed joined with each question id.
* Repeat Exam_Run: :func:`draw_repeat` keeps up to ``count // 2`` earlier ids
  and fills the rest with unseen questions first, then seen ones (Req 15).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from ddi_ai.assessment.models import Question, QuestionBank
from ddi_ai.assessment.quiz_generator import Answer, QuestionResult, score_questions

ExamRunStatus = Literal["open", "submitted", "void"]
OPEN: ExamRunStatus = "open"


class ExamPoolTooSmall(Exception):
    """The Exam_Pool holds fewer unique questions than the exam needs (Req 12.4)."""


class ExamRunLike(Protocol):
    """The field :func:`is_open` reads. A stored run row or a plain record both fit."""

    @property
    def status(self) -> str: ...


@dataclass(frozen=True)
class RepeatDraw:
    """A repeat draw: the kept ids, then the new ids. ``question_ids`` is the presented order."""

    kept_ids: list[str]
    new_ids: list[str]

    @property
    def question_ids(self) -> list[str]:
        return [*self.kept_ids, *self.new_ids]


@dataclass(frozen=True)
class ExamScore:
    """Score of one Exam_Run. ``score`` is ``earned / total``, or 0.0 when the exam has no points."""

    earned: float
    total: float
    score: float
    results: list[QuestionResult] = field(default_factory=list)


def _digest(seed: str, question_id: str) -> str:
    return hashlib.sha256(f"{seed}|{question_id}".encode("utf-8")).hexdigest()


def _unique(questions: Iterable[Question]) -> list[Question]:
    """Each question id once, in first-seen order."""
    seen: set[str] = set()
    out: list[Question] = []
    for question in questions:
        if question.id not in seen:
            seen.add(question.id)
            out.append(question)
    return out


def _by_digest(questions: Iterable[Question], seed: str) -> list[Question]:
    return sorted(questions, key=lambda question: _digest(seed, question.id))


def _score_one(question: Question, answer: Answer | None) -> QuestionResult:
    return score_questions([question], {question.id: answer})[0]


def exam_seed(course_slug: str, run_id: str) -> str:
    """Hex SHA-256 of ``f"{course_slug}|{run_id}"``. Each Exam_Run has its own seed."""
    return hashlib.sha256(f"{course_slug}|{run_id}".encode("utf-8")).hexdigest()


def exam_pool(banks: Iterable[QuestionBank]) -> list[Question]:
    """Questions of the Season_Banks in season order, then bank order. Repeated ids are skipped.

    Banks sort by ``scope_id`` (``s01`` before ``s02``). The sort is stable, so
    banks with the same scope keep the order they were given in.
    """
    ordered = sorted(banks, key=lambda bank: bank.scope_id)
    return _unique(question for bank in ordered for question in bank.questions)


def draw_first_attempt(pool: Sequence[Question], seed: str, count: int) -> list[Question]:
    """The first ``count`` unique questions of ``pool`` in digest order.

    Raises :class:`ExamPoolTooSmall` when the pool holds fewer than ``count``
    unique questions. The exam is never shortened (Req 12.4).
    """
    unique = _unique(pool)
    if len(unique) < count:
        raise ExamPoolTooSmall(f"exam pool holds {len(unique)} unique questions, {count} are needed")
    return _by_digest(unique, seed)[:count]


def draw_repeat(
    pool: Sequence[Question],
    previous_ids: Sequence[str],
    seen_ids: Iterable[str],
    seed: str,
    count: int,
) -> RepeatDraw:
    """Repeat-attempt composition (Req 15).

    * Kept: the previous ids still in the pool, in digest order, up to ``count // 2``.
    * New: candidates outside the kept ids. Unseen candidates come first, then
      seen ones, each group in digest order. Enough of them fill the remaining
      places. If the pool is short of unseen questions, seen ones fill the gap.

    Raises :class:`ExamPoolTooSmall` when the pool holds fewer than ``count``
    unique questions.
    """
    unique = _unique(pool)
    if len(unique) < count:
        raise ExamPoolTooSmall(f"exam pool holds {len(unique)} unique questions, {count} are needed")

    by_id = {question.id: question for question in unique}
    still_in_pool = [by_id[qid] for qid in dict.fromkeys(previous_ids) if qid in by_id]
    kept = [question.id for question in _by_digest(still_in_pool, seed)[: count // 2]]

    kept_set = set(kept)
    seen = set(seen_ids)
    candidates = _by_digest((q for q in unique if q.id not in kept_set), seed)
    unseen_candidates = [q for q in candidates if q.id not in seen]
    seen_candidates = [q for q in candidates if q.id in seen]
    new = [question.id for question in (unseen_candidates + seen_candidates)[: count - len(kept)]]
    return RepeatDraw(kept_ids=kept, new_ids=new)


def score_exam(questions: Sequence[Question], answers: Mapping[str, Answer]) -> ExamScore:
    """Score each drawn question with the stored Answer_Keys.

    ``answers`` maps question id to the learner's answer. Answers for ids that
    are not in ``questions`` are ignored.
    """
    results = [_score_one(question, answers.get(question.id)) for question in questions]
    earned = sum(result.earned for result in results)
    total = sum(result.points for result in results)
    score = earned / total if total else 0.0
    return ExamScore(earned=earned, total=total, score=score, results=results)


def pass_result(earned: float, total: float, pass_mark: float) -> bool:
    """True when ``earned / total`` is at least ``pass_mark`` (Req 12.8)."""
    if total <= 0:
        raise ValueError("total must be positive; an exam with no points is refused by validation")
    return earned / total >= pass_mark


def is_open(run: ExamRunLike) -> bool:
    """True while the run is ``open``. A run takes its one submission at any time (Req 12.7)."""
    return run.status == OPEN
