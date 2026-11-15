"""Property test: learner projection strips answer fields (task 4.6, Property 15).

**Validates: Requirements 13.2, 13.3, 13.4**

* :func:`strip_answer_fields` removes every QUIZ_ANSWER_FIELDS key at every depth,
  keeps every other key and value, is idempotent, and does not change its input.
* :func:`learner_question` returns no QUIZ_ANSWER_FIELDS key and no
  ``learning_outcome_id`` for any valid question.
"""

# Feature: luim-advisor-and-course-creation, Property 15: Learner projection strips answer fields

from __future__ import annotations

import copy
import string
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.assessment.learner_view import QUIZ_ANSWER_FIELDS, learner_question, strip_answer_fields
from ddi_ai.assessment.models import CodeSnippet, Option, Question, RubricCriterion, SourceCitation

PBT_SETTINGS = settings(max_examples=100, deadline=None)

ANSWER_KEYS = sorted(QUIZ_ANSWER_FIELDS)
# Keys that look like answer fields but are not in QUIZ_ANSWER_FIELDS. They must be kept.
NEAR_MISS_KEYS = ["Explanation", "rubric ", "correct_option", "reference-answer", "accepted_answer", "learning_outcome_id"]

KEY = st.one_of(
    st.sampled_from(ANSWER_KEYS),
    st.sampled_from(NEAR_MISS_KEYS),
    st.text(max_size=12),
)
SCALAR = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.floats(allow_nan=False, allow_infinity=False),
    st.text(max_size=20),
)
JSON_DOCUMENT = st.recursive(
    SCALAR,
    lambda children: st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(KEY, children, max_size=4),
    ),
    max_leaves=40,
)

WORD = st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=8)
TEXT = st.text(alphabet=string.ascii_letters + string.digits + " ", min_size=1, max_size=30).filter(
    lambda s: s.strip() != ""
)
LEARNER_ID = st.from_regex(r"[a-z0-9][a-z0-9._-]{0,15}", fullmatch=True)
OPTION_LETTERS = "abcdefgh"  # ordering questions hold up to 8 items


def expected_strip(value: Any) -> Any:
    """The expected result: a copy with every answer key dropped at every depth."""
    if isinstance(value, dict):
        return {k: expected_strip(v) for k, v in value.items() if k not in QUIZ_ANSWER_FIELDS}
    if isinstance(value, list):
        return [expected_strip(v) for v in value]
    return value


def all_keys(value: Any) -> set[str]:
    """Every dict key found at any depth of ``value``."""
    if isinstance(value, dict):
        found = set(value)
        for child in value.values():
            found |= all_keys(child)
        return found
    if isinstance(value, list):
        found: set[str] = set()
        for child in value:
            found |= all_keys(child)
        return found
    return set()


@st.composite
def questions(draw) -> Question:
    """A valid question of any type, with answer material, code and outcome ids drawn at random."""
    qtype = draw(st.sampled_from(["multiple_choice", "true_false", "code_output", "ordering", "short_answer"]))
    code = None
    if qtype == "code_output" or draw(st.booleans()):
        code = CodeSnippet(code=draw(TEXT), language=draw(st.sampled_from(["", "python", "bash"])))

    options: list[Option] = []
    correct_option_ids: list[str] = []
    correct_order: list[str] = []
    rubric: list[RubricCriterion] = []
    reference_answer: str | None = None
    select = "single"

    if qtype == "true_false":
        options = [Option(id="a", text="True"), Option(id="b", text="False")]
        correct_option_ids = [draw(st.sampled_from(["a", "b"]))]
    elif qtype in ("multiple_choice", "code_output"):
        n = draw(st.integers(min_value=3, max_value=6))
        ids = list(OPTION_LETTERS[:n])
        options = [Option(id=i, text=f"Choice {i} {draw(WORD)}") for i in ids]
        if qtype == "multiple_choice" and draw(st.booleans()):
            select = "multiple"
            correct_option_ids = draw(st.lists(st.sampled_from(ids), min_size=1, max_size=n - 1, unique=True))
        else:
            correct_option_ids = [draw(st.sampled_from(ids))]
    elif qtype == "ordering":
        n = draw(st.integers(min_value=2, max_value=8))
        ids = list(OPTION_LETTERS[:n])
        options = [Option(id=i, text=f"Item {i} {draw(WORD)}") for i in ids]
        correct_order = draw(st.permutations(ids))
    else:  # short_answer
        rubric = [RubricCriterion(criterion=draw(TEXT), points=1)]
        reference_answer = draw(TEXT)

    return Question(
        id=draw(LEARNER_ID),
        type=qtype,
        select=select,
        stem=draw(TEXT),
        code=code,
        options=options,
        correct_option_ids=correct_option_ids,
        correct_order=correct_order,
        rubric=rubric,
        reference_answer=reference_answer,
        explanation=draw(TEXT),
        learning_outcome_id=draw(LEARNER_ID),
        source=SourceCitation(lesson_id="s01e01"),
    )


@PBT_SETTINGS
@given(document=JSON_DOCUMENT)
def test_strip_removes_answer_keys_at_every_depth_and_keeps_the_rest(document: Any) -> None:
    """**Validates: Requirements 13.3, 13.4**

    The result equals the document with every QUIZ_ANSWER_FIELDS key removed at every
    depth. No answer key remains, and every other key and value is kept in order.
    """
    result = strip_answer_fields(document)

    assert repr(result) == repr(expected_strip(document))
    assert QUIZ_ANSWER_FIELDS.isdisjoint(all_keys(result))


@PBT_SETTINGS
@given(document=JSON_DOCUMENT)
def test_strip_is_idempotent(document: Any) -> None:
    """**Validates: Requirements 13.3**

    Stripping a stripped document changes nothing.
    """
    once = strip_answer_fields(document)

    assert repr(strip_answer_fields(once)) == repr(once)


@PBT_SETTINGS
@given(document=JSON_DOCUMENT)
def test_strip_does_not_change_its_input(document: Any) -> None:
    """**Validates: Requirements 13.4**

    The stored document keeps its answer keys. The comparison uses repr, so a change in
    type (for example True becoming 1) is caught as well as a change in value.
    """
    snapshot = copy.deepcopy(document)
    before = repr(document)

    strip_answer_fields(document)

    assert repr(document) == before
    assert document == snapshot


@PBT_SETTINGS
@given(question=questions())
def test_learner_question_has_no_answer_fields_or_outcome_id(question: Question) -> None:
    """**Validates: Requirements 13.2, 13.3**

    The pre-submission view has no QUIZ_ANSWER_FIELDS key and no learning_outcome_id
    at any depth.
    """
    view = learner_question(question)
    keys = all_keys(view)

    assert QUIZ_ANSWER_FIELDS.isdisjoint(keys)
    assert "learning_outcome_id" not in keys
