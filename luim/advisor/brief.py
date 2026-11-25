"""Course_Brief model and the slot order of the Luim_Advisor (Requirements 1.1, 1.2, 3.4).

The browser sends the brief with each advisor turn. Text fields are NFC-normalised and trimmed,
then their length is counted in code points. The text rules and the control-character check come
from :mod:`luim.branding.text`. ``next_slot`` is pure: it reads only the brief.
"""

from enum import StrEnum
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)

from luim.api.routers.courses import CertificationOptions, VoiceChoice
from luim.branding.text import (
    RULE_CONTROL_CHARS,
    RULE_TOO_SHORT,
    has_control_chars,
    normalise,
    text_problem,
)

TOPIC_MAX = 120
REASON_MAX = 500
GOAL_MAX = 500
AUDIENCE_MAX = 200
GOAL_ITEM_MAX = 200
GOALS_MAX = 10
OFFERED_SLUGS_MAX = 50

# The slug rule of courses.slug (the same pattern as luim.assessment.models and the courses table).
SLUG_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
SLUG_MAX = 255
Slug = Annotated[str, StringConstraints(pattern=SLUG_PATTERN, max_length=SLUG_MAX)]

_OPTIONAL_TEXT_MAX = {
    "learning_reason": REASON_MAX,
    "professional_goal": GOAL_MAX,
    "audience": AUDIENCE_MAX,
}


class Slot(StrEnum):
    """The question the Luim_Advisor asks next. Values match the advisor response."""

    TOPIC = "topic"
    REASON = "reason"
    GOAL = "goal"


def _clean_text(value: str, max_len: int) -> str:
    """NFC-normalise, reject control characters, trim, then check the length in code points.

    An empty result is allowed here. Callers decide whether empty means "not answered".
    """
    normalised = normalise(value)
    if has_control_chars(normalised):
        raise ValueError(RULE_CONTROL_CHARS)
    trimmed = normalised.strip()
    problem = text_problem(trimmed, 0, max_len)
    if problem is not None:
        raise ValueError(problem)
    return trimmed


class StatedOptions(BaseModel):
    """Course options the Learner stated in the Advisor_Session (Requirement 3.4).

    A key the Learner did not state is absent from ``model_fields_set``. Only stated keys are
    passed on to the Create_Course_Form. A stated key must carry a value, so an explicit null
    is rejected.
    """

    model_config = ConfigDict(extra="forbid")

    children_animation: bool | None = None
    voice: VoiceChoice | None = None
    certification: CertificationOptions | None = None
    labs: bool | None = None

    @model_validator(mode="after")
    def _stated_keys_carry_values(self) -> "StatedOptions":
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"{name} must have a value when stated")
        return self


class CourseBrief(BaseModel):
    """The answers a Learner gives in an Advisor_Session (Requirements 1 and 3).

    ``learning_topic`` is empty until the Learner answers it. The optional text fields are None
    until answered. Blank text is stored as None.
    """

    model_config = ConfigDict(extra="forbid")

    learning_topic: str = Field(default="", max_length=TOPIC_MAX)
    learning_reason: str | None = Field(default=None, max_length=REASON_MAX)
    professional_goal: str | None = Field(default=None, max_length=GOAL_MAX)
    audience: str | None = Field(default=None, max_length=AUDIENCE_MAX)
    goals: list[Annotated[str, Field(max_length=GOAL_MAX)]] = Field(default_factory=list, max_length=GOALS_MAX)
    stated_options: StatedOptions = Field(default_factory=StatedOptions)
    offered_slugs: list[Slug] = Field(default_factory=list, max_length=OFFERED_SLUGS_MAX)

    @field_validator("learning_topic")
    @classmethod
    def _topic(cls, value: str) -> str:
        return _clean_text(value, TOPIC_MAX)

    @field_validator("learning_reason", "professional_goal", "audience")
    @classmethod
    def _optional_text(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        return _clean_text(value, _OPTIONAL_TEXT_MAX[info.field_name]) or None

    @field_validator("goals")
    @classmethod
    def _goals(cls, value: list[str]) -> list[str]:
        cleaned = [_clean_text(item, GOAL_ITEM_MAX) for item in value]
        if any(not item for item in cleaned):
            raise ValueError(RULE_TOO_SHORT)
        return cleaned


def next_slot(brief: CourseBrief) -> Slot | None:
    """The first unanswered slot in the order topic, reason, goal, or None when all are set."""
    if not brief.learning_topic:
        return Slot.TOPIC
    if not brief.learning_reason:
        return Slot.REASON
    if not brief.professional_goal:
        return Slot.GOAL
    return None
