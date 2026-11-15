"""Example tests: repeat practice-exam draw keeps ten questions (task 4.8).

**Validates: Requirements 15.1, 15.2, 15.3, 15.4**

These are fixed examples, not property tests. Each one builds a small pool and
checks the composition of a Repeat_Attempt against a known outcome:

* Pool of 30, ten unseen questions: the 10 new questions are exactly the unseen ones.
* Pool of 25, 15 questions beyond the kept ids (5 unseen, 10 seen): the new
  questions are the 5 unseen ones first, then 5 seen ones in digest order.
* Pool of exactly 20: the 10 kept and 10 new questions cover all 20, with no repeat.
"""

from __future__ import annotations

import hashlib

from ddi_ai.assessment.exam import draw_first_attempt, draw_repeat, exam_seed
from ddi_ai.assessment.models import Option, Question, SourceCitation

COURSE_SLUG = "sourdough-basics"
FIRST_RUN_ID = "11111111-1111-4111-8111-111111111111"
REPEAT_RUN_ID = "22222222-2222-4222-8222-222222222222"
QUESTION_COUNT = 20
KEPT_COUNT = QUESTION_COUNT // 2


def make_question(qid: str, stem: str) -> Question:
    """A valid single-answer multiple-choice question with the given id and stem."""
    return Question(
        id=qid,
        type="multiple_choice",
        select="single",
        stem=stem,
        options=[Option(id="a", text="Alpha"), Option(id="b", text="Beta"), Option(id="c", text="Gamma")],
        correct_option_ids=["a"],
        explanation="Alpha is correct.",
        learning_outcome_id="lo-exam-repeat",
        source=SourceCitation(lesson_id="s01e01"),
    )


def plain_pool(size: int) -> list[Question]:
    """``size`` questions with ids q01, q02, ... and plain stems."""
    return [make_question(f"q{number:02d}", f"Plain question {number:02d}") for number in range(1, size + 1)]


def digest_order(ids: list[str], seed: str) -> list[str]:
    """Ids sorted by the SHA-256 digest of ``f"{seed}|{id}"``, the order Req 12.3 and 15.1 define."""
    return sorted(ids, key=lambda qid: hashlib.sha256(f"{seed}|{qid}".encode("utf-8")).hexdigest())


def first_run_ids(pool: list[Question]) -> list[str]:
    """The ids of the first Exam_Run: 20 questions drawn from the pool."""
    seed = exam_seed(COURSE_SLUG, FIRST_RUN_ID)
    drawn = draw_first_attempt(pool, seed, QUESTION_COUNT)
    assert len(drawn) == QUESTION_COUNT
    return [question.id for question in drawn]


def test_repeat_with_ten_unseen_questions_adds_only_unseen_new_questions() -> None:
    """**Validates: Requirements 15.1, 15.2, 15.4**

    The first run holds 20 seen questions. The other 10 pool questions are unseen.
    The repeat keeps 10 of the previous ids in digest order, and its 10 new
    questions are exactly the unseen ones, in digest order.
    """
    pool = plain_pool(30)
    previous = first_run_ids(pool)
    seen = set(previous)
    unseen = [question.id for question in pool if question.id not in seen]
    assert len(unseen) == 10

    seed = exam_seed(COURSE_SLUG, REPEAT_RUN_ID)
    draw = draw_repeat(pool, previous, previous, seed, QUESTION_COUNT)

    assert len(draw.kept_ids) == KEPT_COUNT
    assert draw.kept_ids == digest_order(previous, seed)[:KEPT_COUNT]

    assert len(draw.new_ids) == KEPT_COUNT
    assert set(draw.new_ids).isdisjoint(draw.kept_ids)
    assert draw.new_ids == digest_order(unseen, seed)


def test_repeat_with_five_unseen_questions_adds_unseen_first_then_seen_in_digest_order() -> None:
    """**Validates: Requirements 15.2, 15.3, 15.4**

    The pool holds 25 questions. The first run holds 20 of them, all seen, which leaves
    5 unseen questions. Beyond the 10 kept ids, 15 candidates remain: 5 unseen and 10 seen.
    The 10 new questions are the 5 unseen ones first, then the first 5 seen candidates in
    digest order.
    """
    pool = plain_pool(25)
    previous = first_run_ids(pool)
    seen = set(previous)
    unseen = [question.id for question in pool if question.id not in seen]
    assert len(unseen) == 5

    seed = exam_seed(COURSE_SLUG, REPEAT_RUN_ID)
    draw = draw_repeat(pool, previous, previous, seed, QUESTION_COUNT)

    assert draw.kept_ids == digest_order(previous, seed)[:KEPT_COUNT]

    seen_candidates = [qid for qid in digest_order(previous, seed) if qid not in set(draw.kept_ids)]
    assert len(seen_candidates) == 10

    assert len(draw.new_ids) == KEPT_COUNT
    assert draw.new_ids[:5] == digest_order(unseen, seed)
    assert draw.new_ids[5:] == seen_candidates[:5]
    assert set(draw.new_ids[5:]) <= seen


def test_repeat_on_pool_of_twenty_covers_all_questions_without_repeat() -> None:
    """**Validates: Requirements 15.4**

    The pool holds exactly 20 questions, all of which the first run presented. The
    repeat keeps 10 and adds the other 10, so the 20 presented ids are the whole pool,
    with no id repeated.
    """
    pool = plain_pool(20)
    previous = first_run_ids(pool)
    assert sorted(previous) == sorted(question.id for question in pool)

    seed = exam_seed(COURSE_SLUG, REPEAT_RUN_ID)
    draw = draw_repeat(pool, previous, previous, seed, QUESTION_COUNT)

    assert len(draw.kept_ids) == KEPT_COUNT
    assert len(draw.new_ids) == KEPT_COUNT
    assert set(draw.new_ids).isdisjoint(draw.kept_ids)

    presented = draw.question_ids
    assert presented == draw.kept_ids + draw.new_ids
    assert len(set(presented)) == QUESTION_COUNT
    assert sorted(presented) == sorted(question.id for question in pool)
