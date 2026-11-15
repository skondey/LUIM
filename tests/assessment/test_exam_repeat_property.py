"""Property test: repeat draw composition (task 4.7, Property 21).

**Validates: Requirements 15.1, 15.2, 15.3, 15.4, 15.6**

* Kept ids: the previous ids still in the pool, in digest order of the seed,
  up to ``count // 2``.
* New ids: no kept id, no repeated id. Unseen candidates come first, then seen
  ones, each group in digest order. Seen questions appear only when the unseen
  candidates run out.
* Presented list: the kept ids followed by the new ids, with ``count`` unique ids.
* A pool with fewer unique questions than ``count`` raises ExamPoolTooSmall.
"""

# Feature: luim-advisor-and-course-creation, Property 21: Repeat draw composition

from __future__ import annotations

import hashlib

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.assessment.exam import ExamPoolTooSmall, draw_repeat, exam_seed
from ddi_ai.assessment.models import Option, Question, SourceCitation

PBT_SETTINGS = settings(max_examples=100, deadline=None)

# 40 shared ids make overlaps between the pool, the previous run and the seen set likely.
ALL_IDS = [f"q{number:02d}" for number in range(1, 41)]
OUTSIDE_ID = st.from_regex(r"X[0-9]{1,4}", fullmatch=True)  # never in a generated pool
COURSE_SLUG = st.from_regex(r"[a-z0-9]{1,10}(-[a-z0-9]{1,10}){0,2}", fullmatch=True)
RUN_ID = st.uuids().map(str)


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


def first_occurrences(questions: list[Question]) -> list[Question]:
    """One question per id, at the position of its first occurrence."""
    first: dict[str, Question] = {}
    for question in questions:
        first.setdefault(question.id, question)
    return list(first.values())


def digest_order(ids: list[str], seed: str) -> list[str]:
    """Ids sorted by the SHA-256 digest of ``f"{seed}|{id}"``."""
    return sorted(ids, key=lambda qid: hashlib.sha256(f"{seed}|{qid}".encode("utf-8")).hexdigest())


def expected_composition(
    pool: list[Question],
    previous_ids: list[str],
    seen_ids: set[str],
    seed: str,
    count: int,
) -> tuple[list[str], list[str]]:
    """Reference kept and new ids, built straight from the Req 15 rules."""
    unique_ids = [question.id for question in first_occurrences(pool)]
    in_pool = set(unique_ids)
    previous_in_pool = [qid for qid in dict.fromkeys(previous_ids) if qid in in_pool]
    kept = digest_order(previous_in_pool, seed)[: count // 2]

    kept_set = set(kept)
    candidates = digest_order([qid for qid in unique_ids if qid not in kept_set], seed)
    unseen = [qid for qid in candidates if qid not in seen_ids]
    seen_left = [qid for qid in candidates if qid in seen_ids]
    new = (unseen + seen_left)[: count - len(kept)]
    return kept, new


@st.composite
def repeat_case(draw) -> tuple[list[Question], list[str], list[str], str, int]:
    """A pool of at least 20 unique questions (ids may repeat), previous ids, seen ids, seed and count.

    Previous and seen ids come from the pool and from outside it. The count is
    between 1 and 20, so it never exceeds the unique questions in the pool.
    """
    ids = draw(st.lists(st.sampled_from(ALL_IDS), min_size=20, max_size=40, unique=True))
    duplicates = draw(st.lists(st.sampled_from(ids), max_size=5))
    pool_ids = draw(st.permutations(ids + duplicates))
    pool = [make_question(qid, f"{qid} stem {index}") for index, qid in enumerate(pool_ids)]

    member_or_outside = st.one_of(st.sampled_from(ids), OUTSIDE_ID)
    previous_ids = draw(st.lists(member_or_outside, max_size=30))
    seen_ids = set(draw(st.lists(member_or_outside, max_size=40)))
    count = draw(st.integers(min_value=1, max_value=20))
    seed = exam_seed(draw(COURSE_SLUG), draw(RUN_ID))
    return pool, previous_ids, sorted(seen_ids), seed, count


@st.composite
def too_small_case(draw) -> tuple[list[Question], list[str], str, int]:
    """A pool with fewer unique questions than ``count``, with repeated ids in it."""
    count = draw(st.integers(min_value=2, max_value=20))
    unique_n = draw(st.integers(min_value=1, max_value=count - 1))
    ids = draw(st.lists(st.sampled_from(ALL_IDS), min_size=unique_n, max_size=unique_n, unique=True))
    duplicates = draw(st.lists(st.sampled_from(ids), max_size=5))
    pool_ids = draw(st.permutations(ids + duplicates))
    pool = [make_question(qid, f"{qid} stem {index}") for index, qid in enumerate(pool_ids)]
    previous_ids = draw(st.lists(st.sampled_from(ids), max_size=count))
    seed = exam_seed(draw(COURSE_SLUG), draw(RUN_ID))
    return pool, previous_ids, seed, count


@PBT_SETTINGS
@given(case=repeat_case())
def test_repeat_draw_composition(case: tuple[list[Question], list[str], list[str], str, int]) -> None:
    """**Validates: Requirements 15.1, 15.2, 15.3, 15.4, 15.6**

    The repeat draw keeps the previous ids still in the pool, in digest order, up to
    ``count // 2``. The new ids avoid the kept ids, unseen questions come before seen
    ones, and the presented list has ``count`` unique ids: the kept ids followed by the
    new ids.
    """
    pool, previous_ids, seen_list, seed, count = case
    seen_ids = set(seen_list)

    draw = draw_repeat(pool, previous_ids, seen_ids, seed, count)
    kept, new = draw.kept_ids, draw.new_ids
    expected_kept, expected_new = expected_composition(pool, previous_ids, seen_ids, seed, count)

    # 15.4: the presented list is kept then new, with count unique ids.
    assert draw.question_ids == kept + new
    assert len(draw.question_ids) == count
    assert len(set(draw.question_ids)) == count

    # 15.1: kept ids are the previous ids in the pool, in digest order, up to count // 2.
    assert kept == expected_kept
    assert len(kept) <= count // 2
    in_pool = {question.id for question in pool}
    assert set(kept) <= in_pool & set(previous_ids)

    # 15.2: new ids avoid the kept ids and repeat no id.
    assert len(set(new)) == len(new)
    assert not set(new) & set(kept)
    assert new == expected_new

    # 15.3: unseen questions are used first. Seen ones fill only what is left over.
    kept_set = set(kept)
    unseen_available = [qid for qid in in_pool if qid not in kept_set and qid not in seen_ids]
    needed = count - len(kept)
    if len(unseen_available) >= needed:
        assert all(qid not in seen_ids for qid in new)
    else:
        assert set(unseen_available) <= set(new)

    # 15.6: a previous id missing from the pool is dropped, and the draw still has count ids.
    previous_distinct = list(dict.fromkeys(previous_ids))
    if all(qid in in_pool for qid in previous_distinct) and len(previous_distinct) >= count // 2:
        assert len(kept) == count // 2


@PBT_SETTINGS
@given(case=too_small_case())
def test_pool_smaller_than_count_raises_exam_pool_too_small(
    case: tuple[list[Question], list[str], str, int],
) -> None:
    """**Validates: Requirements 15.4**

    A pool with fewer unique questions than ``count`` raises ExamPoolTooSmall. Repeated
    ids in the pool do not count toward the total.
    """
    pool, previous_ids, seed, count = case

    with pytest.raises(ExamPoolTooSmall):
        draw_repeat(pool, previous_ids, set(), seed, count)
