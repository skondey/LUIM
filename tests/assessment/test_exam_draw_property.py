"""Property test: exam draw and pool (task 4.4, Property 10).

**Validates: Requirements 12.1, 12.2, 12.3, 12.4**

* Exam_Pool: for random banks, the pool holds each question id once, at the
  position of its first occurrence in season order (banks sorted by scope id).
* First-attempt draw: when the pool holds at least ``count`` unique questions,
  the draw returns exactly ``count`` questions, all from the pool, with no id
  repeated, in SHA-256 digest order of the seed joined with each question id.
* A pool with fewer unique questions than ``count`` raises ExamPoolTooSmall.
* The same seed gives the same draw.
"""

# Feature: luim-advisor-and-course-creation, Property 10: Exam draw and pool

from __future__ import annotations

import hashlib
import string

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.assessment.exam import ExamPoolTooSmall, draw_first_attempt, exam_pool, exam_seed
from ddi_ai.assessment.models import Option, Question, QuestionBank, SourceCitation

PBT_SETTINGS = settings(max_examples=100, deadline=None)

# A small shared alphabet makes banks and pools repeat ids often.
SHARED_IDS = [f"q{number:02d}" for number in range(1, 9)]
QUESTION_ID = st.one_of(
    st.sampled_from(SHARED_IDS),
    st.from_regex(r"[a-z0-9][a-z0-9._-]{0,15}", fullmatch=True),
)
COURSE_SLUG = st.from_regex(r"[a-z0-9]{1,10}(-[a-z0-9]{1,10}){0,2}", fullmatch=True)
RUN_ID = st.uuids().map(str)
STEM = st.text(alphabet=string.ascii_letters, min_size=1, max_size=20)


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
        learning_outcome_id="lo-exam-draw",
        source=SourceCitation(lesson_id="s01e01"),
    )


@st.composite
def question_banks(draw) -> list[QuestionBank]:
    """Banks in random order with distinct season scopes. Ids are unique inside each bank only.

    Each question stem names its bank, so the same id in two banks gives two different
    questions. That lets the test check which occurrence the pool keeps.
    """
    slug = draw(COURSE_SLUG)
    numbers = draw(st.lists(st.integers(min_value=1, max_value=12), max_size=6, unique=True))
    banks: list[QuestionBank] = []
    for number in numbers:
        scope = f"s{number:02d}"
        ids = draw(st.lists(QUESTION_ID, min_size=1, max_size=8, unique=True))
        questions = [make_question(qid, f"{scope} {qid} stem") for qid in ids]
        banks.append(QuestionBank(course_slug=slug, scope_id=scope, questions=questions))
    return banks


@st.composite
def draw_case(draw, enough: bool) -> tuple[list[Question], int, str, str]:
    """A pool of 1-25 questions (ids may repeat), a question count, a course slug and a run id.

    ``enough=True`` picks a count between 1 and the number of unique ids in the pool.
    ``enough=False`` picks a count above that number, up to the pool length plus 5.
    """
    pool = draw(st.lists(st.builds(make_question, qid=QUESTION_ID, stem=STEM), min_size=1, max_size=25))
    unique_count = len({question.id for question in pool})
    if enough:
        count = draw(st.integers(min_value=1, max_value=unique_count))
    else:
        count = draw(st.integers(min_value=unique_count + 1, max_value=len(pool) + 5))
    return pool, count, draw(COURSE_SLUG), draw(RUN_ID)


def first_occurrences(questions: list[Question]) -> dict[str, Question]:
    first: dict[str, Question] = {}
    for question in questions:
        first.setdefault(question.id, question)
    return first


def digest_order(ids: list[str], seed: str) -> list[str]:
    """Ids sorted by the SHA-256 digest of ``f"{seed}|{id}"``, the order Req 12.3 defines."""
    return sorted(ids, key=lambda qid: hashlib.sha256(f"{seed}|{qid}".encode("utf-8")).hexdigest())


@PBT_SETTINGS
@given(banks=question_banks())
def test_pool_holds_each_id_once_in_first_occurrence_order(banks: list[QuestionBank]) -> None:
    """**Validates: Requirements 12.1, 12.2**

    The pool equals the questions of the banks in season order, keeping only the first
    occurrence of each id.
    """
    pool = exam_pool(banks)

    expected: list[Question] = []
    seen: set[str] = set()
    for bank in sorted(banks, key=lambda bank: bank.scope_id):
        for question in bank.questions:
            if question.id not in seen:
                seen.add(question.id)
                expected.append(question)

    assert pool == expected
    assert len({question.id for question in pool}) == len(pool)


@PBT_SETTINGS
@given(case=draw_case(enough=True))
def test_draw_returns_count_unique_pool_questions_in_digest_order(
    case: tuple[list[Question], int, str, str],
) -> None:
    """**Validates: Requirements 12.1, 12.2, 12.3**

    With at least ``count`` unique questions, the draw returns exactly ``count`` questions.
    They are all from the pool, have distinct ids, and follow digest order.
    """
    pool, count, slug, run_id = case
    seed = exam_seed(slug, run_id)

    drawn = draw_first_attempt(pool, seed, count)

    assert len(drawn) == count
    drawn_ids = [question.id for question in drawn]
    assert len(set(drawn_ids)) == count

    first = first_occurrences(pool)
    for question in drawn:
        assert question == first[question.id]

    unique_ids = list(dict.fromkeys(question.id for question in pool))
    assert drawn_ids == digest_order(unique_ids, seed)[:count]


@PBT_SETTINGS
@given(case=draw_case(enough=False))
def test_pool_smaller_than_count_raises_exam_pool_too_small(
    case: tuple[list[Question], int, str, str],
) -> None:
    """**Validates: Requirements 12.4**

    When the pool holds fewer unique questions than ``count``, the draw raises
    ExamPoolTooSmall. Repeated ids in the pool do not count toward the total.
    """
    pool, count, slug, run_id = case
    seed = exam_seed(slug, run_id)

    with pytest.raises(ExamPoolTooSmall):
        draw_first_attempt(pool, seed, count)


@PBT_SETTINGS
@given(case=draw_case(enough=True))
def test_same_seed_gives_same_draw(case: tuple[list[Question], int, str, str]) -> None:
    """**Validates: Requirements 12.3**

    The same course slug and run id give the same seed, and the same seed gives the same draw.
    """
    pool, count, slug, run_id = case

    seed_a = exam_seed(slug, run_id)
    seed_b = exam_seed(slug, run_id)
    assert seed_a == seed_b

    assert draw_first_attempt(pool, seed_a, count) == draw_first_attempt(list(pool), seed_b, count)
