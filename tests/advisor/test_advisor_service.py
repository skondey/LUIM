"""Example coverage for the Luim_Advisor service (task 10.8).

**Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.5, 2.2, 2.3, 2.4, 4.1, 4.2**

These tests exercise the service boundary with a fake provider and a recording guard. Catalogue
recommendations still use the production scoring code and real ``CatalogueEntry`` values.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from types import SimpleNamespace

import pytest

from ddi_ai.access.model import Subject
from ddi_ai.advisor.brief import CourseBrief, Slot
from ddi_ai.advisor.service import AdvisorService
from ddi_ai.assistant.guard import REFUSAL_MESSAGE, check_message
from ddi_ai.assistant.response import AssistantResponse
from ddi_ai.assistant.service import PROVIDER_CONFIG_MESSAGE, UNAVAILABLE_MESSAGE
from ddi_ai.billing.catalogue import CatalogueEntry, CourseListing, CourseRecord
from ddi_ai.llm.errors import LLMConfigError


LEARNER = Subject(user_id="0b8f3c1e-6a59-4c1c-9a57-2f2b8f0d6d11", role="student", email_verified=True)
CONFIG = SimpleNamespace(app=SimpleNamespace(name="Luim"), assistant=SimpleNamespace(max_message_chars=200))


class FakeLLM:
    """Synchronous reply adapter accepted by ``AdvisorService`` for focused examples."""

    def __init__(self, reply: str = "What would you like to learn?", error: Exception | None = None) -> None:
        self.reply_text = reply
        self.error = error
        self.calls: list[list[dict[str, str]]] = []

    def reply(self, messages: Sequence[Mapping[str, str]]) -> str:
        self.calls.append([dict(message) for message in messages])
        if self.error is not None:
            raise self.error
        return self.reply_text


class RecordingGuard:
    """Small guard double that keeps the framework boundary observable."""

    max_actions = 3
    secrets: tuple[str, ...] = ()
    allowed_values: tuple[str, ...] = ()
    kb = None

    def __init__(self, *, secrets: tuple[str, ...] = (), filtered_message: str | None = None) -> None:
        self.secrets = secrets
        self.filtered_message = filtered_message
        self.checked_messages: list[str] = []
        self.filtered_messages: list[str] = []

    def check_message(self, message: str):
        self.checked_messages.append(message)
        return check_message(message, 200)

    def filter(self, response: AssistantResponse, _subject: Subject, **_kwargs):
        self.filtered_messages.append(response.message)
        if self.filtered_message is not None:
            return AssistantResponse(message=self.filtered_message)
        return response


def course(slug: str, title: str, program_name: str | None = None) -> CatalogueEntry:
    """Build the smallest catalogue entry needed by recommendation scoring."""
    return CatalogueEntry(
        CourseListing(slug=slug, kind="catalogue", for_sale=True),
        CourseRecord(
            slug=slug,
            title=title,
            status="published",
            level="beginner",
            course_json={
                "program_name": program_name or title,
                "seasons": [],
            },
        ),
    )


def completed_brief(**changes: object) -> CourseBrief:
    values: dict[str, object] = {
        "learning_topic": "python",
        "learning_reason": "career change",
        "professional_goal": "become a developer",
    }
    values.update(changes)
    return CourseBrief(**values)


@pytest.mark.parametrize(
    ("brief", "expected_slot"),
    [
        (CourseBrief(), Slot.TOPIC),
        (CourseBrief(learning_topic="python"), Slot.REASON),
        (CourseBrief(learning_topic="python", learning_reason="career change"), Slot.GOAL),
    ],
    ids=["topic-first", "reason-after-topic", "goal-after-reason"],
)
async def test_advisor_asks_topic_reason_then_goal(brief: CourseBrief, expected_slot: Slot) -> None:
    service = AdvisorService(llm=FakeLLM(), guard=RecordingGuard(), listed=[])

    turn = await service.turn(LEARNER, brief, "I want help choosing a course", CONFIG)

    assert turn.next_slot == expected_slot.value
    assert turn.question == turn.message
    assert turn.recommendations == ()


async def test_advisor_does_not_recommend_until_all_brief_slots_are_complete() -> None:
    llm = FakeLLM()
    service = AdvisorService(
        llm=llm,
        guard=RecordingGuard(),
        listed=[course("python-course", "Python Career Course", "python")],
    )

    turn = await service.turn(
        LEARNER,
        CourseBrief(learning_topic="python", learning_reason="career change"),
        "I want a course recommendation",
        CONFIG,
    )

    assert turn.next_slot == Slot.GOAL.value
    assert turn.recommendations == ()
    assert len(llm.calls) == 1


async def test_advisor_returns_recommendation_after_brief_is_complete() -> None:
    service = AdvisorService(
        llm=FakeLLM("I found a course that fits your brief."),
        guard=RecordingGuard(),
        listed=[course("python-course", "Python Career Course", "python")],
    )

    turn = await service.turn(LEARNER, completed_brief(), "Please recommend a course", CONFIG)

    assert turn.next_slot is None
    assert [item.slug for item in turn.recommendations] == ["python-course"]
    assert 'Matches your learning topic "python".' in turn.recommendations[0].reason


async def test_advisor_excludes_courses_already_offered() -> None:
    service = AdvisorService(
        llm=FakeLLM("Here are the remaining options."),
        guard=RecordingGuard(),
        listed=[
            course("python-course", "Python Career Course", "python"),
            course("cloud-course", "Cloud Career Course", "career"),
        ],
    )
    brief = completed_brief(offered_slugs=["python-course"])

    turn = await service.turn(LEARNER, brief, "Show me other options", CONFIG)

    assert [item.slug for item in turn.recommendations] == ["cloud-course"]
    assert "python-course" not in {item.slug for item in turn.recommendations}


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (RuntimeError("provider is down"), UNAVAILABLE_MESSAGE),
        (LLMConfigError("provider key is missing"), PROVIDER_CONFIG_MESSAGE),
    ],
    ids=["provider-unavailable", "provider-not-configured"],
)
async def test_provider_failure_returns_framework_message_without_recommendation(
    error: Exception, expected: str
) -> None:
    llm = FakeLLM(error=error)
    service = AdvisorService(
        llm=llm,
        guard=RecordingGuard(),
        listed=[course("python-course", "Python Career Course", "python")],
    )

    turn = await service.turn(LEARNER, completed_brief(), "Please recommend a course", CONFIG)

    assert turn.message == expected
    assert turn.recommendations == ()
    assert len(llm.calls) == 1


async def test_guard_runs_on_message_and_reply_and_controls_visible_reply() -> None:
    guard = RecordingGuard(filtered_message="Please tell me your learning topic.")
    service = AdvisorService(llm=FakeLLM("unfiltered provider reply"), guard=guard, listed=[])

    turn = await service.turn(LEARNER, CourseBrief(), "  I need course advice  ", CONFIG)

    assert guard.checked_messages == ["  I need course advice  "]
    assert guard.filtered_messages == ["unfiltered provider reply"]
    assert turn.message == "Please tell me your learning topic."


async def test_guard_refuses_sensitive_message_before_calling_provider() -> None:
    guard = RecordingGuard(secrets=("learner-secret-value",))
    llm = FakeLLM()
    service = AdvisorService(llm=llm, guard=guard, listed=[])

    turn = await service.turn(LEARNER, CourseBrief(), "My learner-secret-value is here", CONFIG)

    assert turn.message == REFUSAL_MESSAGE
    assert turn.recommendations == ()
    assert llm.calls == []


async def test_guard_rejects_unheld_price_without_showing_the_value() -> None:
    service = AdvisorService(
        llm=FakeLLM("The course costs $10."),
        guard=RecordingGuard(),
        listed=[],
    )

    turn = await service.turn(LEARNER, CourseBrief(), "How much does it cost?", CONFIG)

    assert turn.message == REFUSAL_MESSAGE
    assert "$10" not in turn.message
    assert turn.recommendations == ()


def assert_product_name_is_data_only(system_prompt: str, product_name: str) -> None:
    """The name is a JSON field in the advisor data block and absent from the instruction text."""
    # The instruction sentence also mentions "<advisor_data> as product_name", so anchor on the JSON
    # object that opens the data block.
    instructions, _, rest = system_prompt.partition("<advisor_data>{")
    data_json, _, _ = ("{" + rest).partition("</advisor_data>")
    assert product_name not in instructions
    assert json.loads(data_json)["product_name"] == product_name


async def test_system_prompt_names_the_org_product_and_falls_back_to_the_app_name() -> None:
    async def org_names() -> SimpleNamespace:
        return SimpleNamespace(product_name="Acme Learn")

    named = FakeLLM()
    service = AdvisorService(llm=named, guard=RecordingGuard(), listed=[], names=org_names)
    await service.turn(LEARNER, CourseBrief(), "I want help choosing a course", CONFIG)
    assert_product_name_is_data_only(named.calls[0][0]["content"], "Acme Learn")

    fallback = FakeLLM()
    service = AdvisorService(llm=fallback, guard=RecordingGuard(), listed=[])
    await service.turn(LEARNER, CourseBrief(), "I want help choosing a course", CONFIG)
    assert_product_name_is_data_only(fallback.calls[0][0]["content"], "Luim")
