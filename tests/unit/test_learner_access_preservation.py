"""Preservation tests, spec ``author-voice-and-video-quality-fix``, Property 2 (bugfix.md 3.24).

While a course is edited, re-narrated or extended, Learners keep seeing only its published
(QA-passed) lessons, and their Entitlements decide access exactly as before.

Observed on the unfixed code (read, not run):

* ``lesson_availability(course, failed)`` (``ddi_ai/api/routers/courses.py``) marks a lesson
  ``{"available": False, "status": QUALITY_FAILED, ...}`` iff it is in the lesson-status map,
  otherwise ``{"available": True, "status": "available"}``. It reads no metadata, so a
  metadata edit cannot change it.
* ``decide`` (``ddi_ai/access/decide.py``) is pure: a Learner reaches course content iff an
  active Entitlement covers the course at decision time; the course's content is not an input.
  ``tests/access/test_decide_property.py`` checks the full matrix; this file pins the Learner
  case next to an edit.

No new seam exists yet for "replacement lessons stay unpublished until QA passes" (that is
new behaviour of the C8 fix), so this file pins the availability map and the access decision only.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.access.decide import decide
from ddi_ai.access.model import LEARNER, Allow, Deny, Entitlement, Policy, ResourceFacts, Scope, Subject
from ddi_ai.api.routers.courses import lesson_availability
from ddi_ai.publisher.packager import QUALITY_FAILED
from tests.unit.author_fix_helpers import SLUG, make_course

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
COURSE = make_course()
LESSON_IDS = [lesson.id for lesson in COURSE.lessons]

edits = st.fixed_dictionaries(
    {},
    optional={
        "title": st.sampled_from(["Docker: The Complete Course", "Docker for Teams"]),
        "level": st.sampled_from(["beginner", "intermediate", "advanced"]),
        "language": st.sampled_from(["en", "fr", "de"]),
    },
)


@settings(max_examples=100, deadline=None)
@given(failed=st.sets(st.sampled_from(LESSON_IDS), max_size=8), edit=edits)
def test_learners_see_the_same_published_lessons_during_a_metadata_edit(failed, edit):
    """**Validates: Requirements 3.24** (Property 2)."""
    status = {lid: {"status": QUALITY_FAILED} for lid in failed}
    before = lesson_availability(COURSE, status)
    edited = COURSE.model_copy(update=edit)

    after = lesson_availability(edited, status)

    assert after == before
    assert set(after) == set(LESSON_IDS)
    for lid, row in after.items():
        assert row["available"] is (lid not in failed)
        assert row["status"] == (QUALITY_FAILED if lid in failed else "available")


def _resolver(*_args, **_kwargs):  # stands in for the route's course scope resolver
    return None


@settings(max_examples=50, deadline=None)
@given(
    status=st.sampled_from(["active", "expired", "revoked"]),
    offset=st.integers(min_value=-48, max_value=48),
    other_course=st.booleans(),
)
def test_learner_course_access_depends_only_on_the_entitlement(status, offset, other_course):
    """**Validates: Requirements 3.24**: a course edit never grants or removes a Learner's access."""
    granted = Scope.course("kubernetes" if other_course else SLUG)
    entitlement = Entitlement(scope=granted, status=status, valid_until=NOW + timedelta(hours=offset))
    learner = Subject(user_id="learner-1", role=LEARNER, email_verified=True, entitlements=frozenset({entitlement}))
    policy = Policy(entitlement=_resolver, production=True)
    facts = ResourceFacts(now=NOW, scope=Scope.course(SLUG), plan_ref="plan-course-docker")

    decision = decide(learner, policy, facts)

    if status == "active" and offset > 0 and not other_course:
        assert decision == Allow("entitlement")
    else:
        assert isinstance(decision, Deny) and decision.status == 402
        assert decision.plan_ref == "plan-course-docker"
