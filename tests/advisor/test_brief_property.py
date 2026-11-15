"""Property test: advisor slot order (luim-advisor-and-course-creation task 10.2).

**Validates: Requirements 1.1, 1.2**

For any valid Course_Brief, ``next_slot`` returns the first unset slot in the order Learning_Topic,
Learning_Reason, Professional_Goal, and returns None when all three are set. For any brief whose
Learning_Topic is empty, ``next_slot`` returns TOPIC.
"""

# Feature: luim-advisor-and-course-creation, Property 5: Advisor slot order

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.advisor.brief import (
    AUDIENCE_MAX,
    GOAL_ITEM_MAX,
    GOAL_MAX,
    GOALS_MAX,
    OFFERED_SLUGS_MAX,
    REASON_MAX,
    TOPIC_MAX,
    CourseBrief,
    Slot,
    StatedOptions,
    next_slot,
)
from ddi_ai.branding.text import normalise

_SLUG = st.from_regex(r"[a-z0-9]{1,12}(?:-[a-z0-9]{1,12}){0,3}", fullmatch=True)


def _valid_text(max_len: int) -> st.SearchStrategy[str]:
    """Non-blank text the brief validators accept: no control characters (Cc covers U+0000-U+001F
    and U+007F-U+009F), no surrogates, NFC-normalised, and within ``max_len`` code points."""
    return (
        st.text(alphabet=st.characters(blacklist_categories=("Cc", "Cs")), max_size=max_len)
        .map(normalise)
        .filter(lambda value: len(value.strip()) > 0 and len(value) <= max_len)
    )


_stated_options = st.fixed_dictionaries(
    {},
    optional={"children_animation": st.booleans(), "labs": st.booleans()},
).map(lambda fields: StatedOptions(**fields))


def _brief(topic: st.SearchStrategy[str]) -> st.SearchStrategy[CourseBrief]:
    """Valid briefs whose learning_topic is drawn from ``topic``. Unset optional fields are None."""
    return st.fixed_dictionaries(
        {
            "learning_topic": topic,
            "learning_reason": st.none() | _valid_text(REASON_MAX),
            "professional_goal": st.none() | _valid_text(GOAL_MAX),
            "audience": st.none() | _valid_text(AUDIENCE_MAX),
            "goals": st.lists(_valid_text(GOAL_ITEM_MAX), max_size=min(GOALS_MAX, 5)),
            "stated_options": _stated_options,
            "offered_slugs": st.lists(_SLUG, max_size=min(OFFERED_SLUGS_MAX, 5)),
        }
    ).map(CourseBrief.model_validate)


# A topic is either unanswered ("") or valid text within the topic limit.
briefs = _brief(st.one_of(st.just(""), _valid_text(TOPIC_MAX)))
briefs_without_topic = _brief(st.just(""))


def _expected_slot(brief: CourseBrief) -> Slot | None:
    """The slot order from Property 5, written out independently of ``next_slot``."""
    if brief.learning_topic == "":
        return Slot.TOPIC
    if brief.learning_reason is None:
        return Slot.REASON
    if brief.professional_goal is None:
        return Slot.GOAL
    return None


@settings(max_examples=100)
@given(brief=briefs)
def test_next_slot_returns_first_unset_slot_in_order(brief: CourseBrief) -> None:
    assert next_slot(brief) == _expected_slot(brief)


@settings(max_examples=100)
@given(brief=briefs_without_topic)
def test_empty_learning_topic_always_asks_topic_first(brief: CourseBrief) -> None:
    assert next_slot(brief) is Slot.TOPIC
