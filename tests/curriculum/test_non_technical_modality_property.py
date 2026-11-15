"""Property test: non-code domains never get a code or terminal modality (Requirement 5.4).

For any topic whose domain is outside ``CODE_DOMAINS`` and any list of proposed
hands-on modalities (with any practice style and physical-skill flag), the
modalities the curriculum engine assigns contain neither ``terminal_sandbox``
nor ``code_sandbox``. This covers the topic-map choice
(``_hands_on_modality``), the physical-skill choice
(``default_practice_modality``) and the lesson-level plan
(``default_practice``) for a proposed modality.
"""

# Feature: luim-advisor-and-course-creation, Property 3: Non-code modalities for non-technical topics
from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.agents.research_models import DOMAINS, Concept, TopicMap
from ddi_ai.curriculum.engine import (
    CODE_DOMAINS,
    CODE_MODALITIES,
    PRACTICE_STYLE_MODALITY,
    _hands_on_modality,
    default_practice,
    default_practice_modality,
)
from ddi_ai.models.practice import PRACTICE_MODALITIES

NON_CODE_DOMAINS: tuple[str, ...] = tuple(d for d in DOMAINS if d not in CODE_DOMAINS)

NON_CODE_DOMAIN = st.sampled_from(NON_CODE_DOMAINS)
# Mix of known modalities (including the code ones), explicit code modalities
# for a higher hit rate, and arbitrary text that a topic map may carry.
PROPOSED_MODALITY = st.one_of(
    st.sampled_from(PRACTICE_MODALITIES),
    st.sampled_from(sorted(CODE_MODALITIES)),
    st.text(max_size=24),
)
PROPOSED_MODALITIES = st.lists(PROPOSED_MODALITY, max_size=6)
PRACTICE_STYLE = st.one_of(
    st.none(),
    st.sampled_from(sorted(PRACTICE_STYLE_MODALITY)),
    st.text(max_size=16),
)
PHYSICAL_SKILL = st.booleans()


def _topic_map(
    domain: str, proposed: list[str], practice_style: str | None, physical_skill: bool
) -> TopicMap:
    """A minimal valid topic map carrying the proposed practice metadata."""
    return TopicMap(
        program_name="Sourdough baking",
        resolved_name="Sourdough baking",
        domain=domain,
        categories=["Starters"],
        concepts=[
            Concept(
                id="starter-feeding",
                name="Feeding a starter",
                category="Starters",
                difficulty="beginner",
            )
        ],
        practice_style=practice_style,
        practice_modalities=list(proposed),
        physical_skill=physical_skill,
    )


@settings(max_examples=200)
@given(
    domain=NON_CODE_DOMAIN,
    proposed=PROPOSED_MODALITIES,
    practice_style=PRACTICE_STYLE,
    physical_skill=PHYSICAL_SKILL,
)
def test_topic_map_modality_avoids_code_sandboxes_for_non_code_domains(
    domain: str,
    proposed: list[str],
    practice_style: str | None,
    physical_skill: bool,
) -> None:
    topic_map = _topic_map(domain, proposed, practice_style, physical_skill)

    assert _hands_on_modality(topic_map) not in CODE_MODALITIES


@settings(max_examples=200)
@given(
    domain=NON_CODE_DOMAIN,
    proposed=PROPOSED_MODALITIES,
    practice_style=PRACTICE_STYLE,
    physical_skill=PHYSICAL_SKILL,
)
def test_default_practice_modality_avoids_code_sandboxes_for_non_code_domains(
    domain: str,
    proposed: list[str],
    practice_style: str | None,
    physical_skill: bool,
) -> None:
    topic_map = _topic_map(domain, proposed, practice_style, physical_skill)

    assert default_practice_modality(topic_map) not in CODE_MODALITIES


@settings(max_examples=200)
@given(
    domain=NON_CODE_DOMAIN,
    proposed=PROPOSED_MODALITY,
    physical=PHYSICAL_SKILL,
)
def test_practical_lesson_plan_avoids_code_sandboxes_for_non_code_domains(
    domain: str,
    proposed: str,
    physical: bool,
) -> None:
    plan = default_practice(True, proposed, "Feed a starter on schedule", domain=domain, physical=physical)

    assert plan.modality not in CODE_MODALITIES
