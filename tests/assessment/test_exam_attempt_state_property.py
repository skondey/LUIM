"""Property test: exam attempt state machine (task 5.4, Property 14).

**Validates: Requirements 12.7, 12.10**

For any sequence of submissions against one Exam_Run, the first submission while the run is
open is accepted and the run becomes submitted. Every later submission is refused with
``exam_already_submitted``, and the stored score remains the score from the first submission.
Practice exams have no time limit.
"""

# Feature: luim-advisor-and-course-creation, Property 14: Exam attempt state machine

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.assessment.exam_store import (
    ExamAlreadySubmitted,
    ExamRunConflict,
    InMemoryExamStore,
    NewExamRun,
)

PBT_SETTINGS = settings(max_examples=200, deadline=None)

START = datetime(2026, 1, 15, 9, 0, tzinfo=timezone.utc)
TOTAL = 20.0
COURSE_SLUG = "practice-course"


@dataclass(frozen=True)
class Attempt:
    """One submission: the points earned and the passed flag."""

    earned: float
    passed: bool


@st.composite
def scenarios(draw) -> list[Attempt]:
    """Generate one or more submissions against a single untimed exam run."""
    return draw(
        st.lists(
            st.builds(
                Attempt,
                earned=st.floats(min_value=0, max_value=TOTAL, allow_nan=False, allow_infinity=False),
                passed=st.booleans(),
            ),
            min_size=1,
            max_size=12,
        )
    )


async def play(attempts: list[Attempt]) -> None:
    """Run submissions against one fresh run and check the state transition model."""
    store = InMemoryExamStore()
    user_id = uuid.uuid4()
    run_id = uuid.uuid4()
    created = await store.create(
        NewExamRun(
            id=run_id,
            user_id=user_id,
            course_slug=COURSE_SLUG,
            kept_question_ids=["q-kept"],
            new_question_ids=["q-new"],
            previous_run_id=None,
            count=2,
            pass_mark=0.5,
            started_at=START,
        )
    )
    assert created.status == "open"

    state = "open"
    scored: Attempt | None = None

    for attempt in attempts:
        expected: type[ExamRunConflict] | None
        if state == "open":
            expected = None
            state, scored = "submitted", attempt
        else:
            expected = ExamAlreadySubmitted

        observed: type[ExamRunConflict] | None
        refusal_code: str | None = None
        try:
            outcome = await store.submit(
                user_id, run_id, earned=attempt.earned, total=TOTAL, passed=attempt.passed
            )
        except ExamRunConflict as refusal:
            observed = type(refusal)
            refusal_code = refusal.code
            outcome = None
        else:
            observed = None

        assert observed is expected, (attempt, state, observed, expected)
        assert refusal_code == (None if expected is None else "exam_already_submitted")
        if outcome is not None:
            assert outcome.status == "submitted"
            assert outcome.submitted_at is not None
            assert outcome.earned == attempt.earned
            assert outcome.total == TOTAL
            assert outcome.passed == attempt.passed

        stored = await store.get(user_id, run_id)
        assert stored is not None
        assert stored.status == state
        if scored is not None:
            assert stored.earned == scored.earned
            assert stored.total == TOTAL
            assert stored.passed == scored.passed
            assert stored.submitted_at is not None
        else:
            assert stored.earned is None
            assert stored.total is None
            assert stored.passed is None
            assert stored.submitted_at is None


@PBT_SETTINGS
@given(scenarios())
def test_exam_attempt_state_machine(attempts: list[Attempt]) -> None:
    asyncio.run(play(attempts))
