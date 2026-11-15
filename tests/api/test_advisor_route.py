"""Focused route coverage for the optional Luim_Advisor chat brief (task 10.10).

The tests use the existing AssistantService route harness and inject only a small advisor
turn recorder. The assistant still runs its real preparation and SSE streaming path, so
advisor support cannot bypass the existing guard, ownership, or rate-limit behavior.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import HTTPConnection

from ddi_ai.access.gate import AccessDenied, Gate, access_denied_handler, bearer_token
from ddi_ai.access.model import ANONYMOUS, Subject
from ddi_ai.access.registry import check_route_policies
from ddi_ai.api.routers import ROUTERS
from ddi_ai.api.routers import assistant as assistant_routes
from ddi_ai.advisor.brief import CourseBrief
from ddi_ai.advisor.service import AdvisorTurn
from ddi_ai.assistant.service import RateLimits
from ddi_ai.security.errors import install_error_handlers
from tests.assistant.service_fakes import World, build_world

MESSAGES = assistant_routes.MESSAGES_PATH
SUPPORT = assistant_routes.SUPPORT_PATH
TOKEN_A = "learner-a-token"
TOKEN_B = "learner-b-token"
LEARNER_A = Subject(user_id="15d0c7a5-6e4f-4a8b-9c10-111111111111", role="student", email_verified=True)
LEARNER_B = Subject(user_id="25d0c7a5-6e4f-4a8b-9c10-222222222222", role="student", email_verified=True)


class TokenGate(Gate):
    """Access_Gate test double that still exercises the route's real dependency."""

    def __init__(self, subjects: dict[str, Subject]) -> None:
        super().__init__(verifier=None, accounts=None)  # type: ignore[arg-type]
        self.subjects = subjects

    async def subject_for(self, conn: HTTPConnection) -> Subject:
        token = bearer_token(conn)
        return self.subjects.get(token, ANONYMOUS) if token else ANONYMOUS


@dataclass
class RecordingAdvisor:
    """Advisor service double that records the caller and validated brief."""

    turn_result: AdvisorTurn = field(
        default_factory=lambda: AdvisorTurn(
            message="Tell me more about your learning goals.",
            next_slot="reason",
            question="Why do you want to learn this topic?",
        )
    )
    calls: list[tuple[Subject, CourseBrief, str, Any]] = field(default_factory=list)

    async def turn(self, subject: Subject, brief: CourseBrief, message: str, config: Any) -> AdvisorTurn:
        self.calls.append((subject, brief, message, config))
        return self.turn_result


def build_app(world: World, advisor: RecordingAdvisor, subjects: dict[str, Subject] | None = None) -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)
    app.add_exception_handler(AccessDenied, access_denied_handler)
    app.include_router(assistant_routes.router)
    app.state.access_gate = TokenGate(subjects or {})
    app.state.assistant_service = world.service
    app.state.support_handoff = world.handoff
    app.state.assistant_conversations = world.log
    app.state.advisor_service = advisor
    return app


def client_for(
    world: World,
    advisor: RecordingAdvisor,
    subjects: dict[str, Subject] | None = None,
) -> TestClient:
    return TestClient(build_app(world, advisor, subjects), base_url="https://testserver")


def sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in text.strip().split("\n\n"):
        name_line, data_line = block.split("\n")
        events.append(
            (
                name_line.removeprefix("event: "),
                json.loads(data_line.removeprefix("data: ")),
            )
        )
    return events


def brief_payload(**changes: Any) -> dict[str, Any]:
    brief: dict[str, Any] = {
        "learning_topic": "python",
        "learning_reason": "career change",
        "professional_goal": "become a developer",
    }
    brief.update(changes)
    return {"advisor": {"brief": brief}}


# ------------------------------------------------------------------ registration and existing route


def test_advisor_reuses_existing_chat_route_and_creates_no_second_endpoint() -> None:
    assert assistant_routes.router in ROUTERS
    paths = {route.path for route in assistant_routes.router.routes}  # type: ignore[attr-defined]
    assert paths == {MESSAGES, SUPPORT}
    assert check_route_policies(assistant_routes.router) == []


def test_chat_without_advisor_brief_keeps_existing_sse_behavior() -> None:
    world = build_world()
    advisor = RecordingAdvisor()
    with client_for(world, advisor) as client:
        response = client.post(MESSAGES, json={"message": "How do I start?"})

    assert response.status_code == 200, response.text
    events = sse(response.text)
    assert events[0][0] == "meta"
    assert events[-1][0] == "done"
    assert "advisor" not in events[-1][1]
    assert advisor.calls == []
    assert world.llm.calls, "the existing AssistantService/LLM path must still handle the turn"


def test_advisor_brief_is_optional_and_done_event_contains_advisor_metadata() -> None:
    world = build_world()
    advisor = RecordingAdvisor()
    brief = CourseBrief(**brief_payload()["advisor"]["brief"])

    with client_for(world, advisor) as client:
        response = client.post(MESSAGES, json={**brief_payload(), "message": "Please guide me."})

    assert response.status_code == 200, response.text
    events = sse(response.text)
    assert events[-1][0] == "done"
    assert events[-1][1]["advisor"] == {
        "next_slot": "reason",
        "question": "Why do you want to learn this topic?",
        "recommendations": [],
    }
    assert len(advisor.calls) == 1
    assert advisor.calls[0][1] == brief
    assert advisor.calls[0][2] == "Please guide me."


# ------------------------------------------------------------------ request validation and existing protections


@pytest.mark.parametrize(
    "body",
    [
        {"message": "Help", "advisor": {"brief": {"learning_topic": "python", "unexpected": "x"}}},
        {"message": "Help", "advisor": {"extra": "x", "brief": {}}},
        {"message": "Help", "advisor": {"brief": "python"}},
        {"message": "Help", "advisor": {"brief": {"learning_topic": 42}}},
        {"message": "Help", "unexpected": True},
    ],
    ids=["extra-brief-field", "extra-advisor-field", "brief-wrong-type", "field-wrong-type", "extra-message-field"],
)
def test_malformed_or_extra_advisor_fields_are_rejected(body: dict[str, Any]) -> None:
    world = build_world()
    advisor = RecordingAdvisor()
    with client_for(world, advisor) as client:
        response = client.post(MESSAGES, json=body)

    assert response.status_code == 422
    assert advisor.calls == []
    assert world.llm.calls == []


def test_advisor_does_not_bypass_existing_guard() -> None:
    world = build_world()
    advisor = RecordingAdvisor()
    with client_for(world, advisor) as client:
        response = client.post(MESSAGES, json={**brief_payload(), "message": "   "})

    assert response.status_code == 422
    assert response.json()["error"] == "message_empty"
    assert advisor.calls == []
    assert world.llm.calls == []


def test_advisor_preserves_existing_rate_limit() -> None:
    world = build_world(rate_limits=RateLimits(anon_per_min=1))
    advisor = RecordingAdvisor()
    with client_for(world, advisor) as client:
        first = client.post(MESSAGES, json={**brief_payload(), "message": "one"})
        second = client.post(MESSAGES, json={**brief_payload(), "message": "two"})

    assert first.status_code == 200
    assert second.status_code == 429
    assert second.json()["error"] == "assistant_rate_limited"
    assert len(advisor.calls) == 1


def test_advisor_preserves_public_auth_and_conversation_isolation() -> None:
    world = build_world()
    advisor = RecordingAdvisor()
    subjects = {TOKEN_A: LEARNER_A, TOKEN_B: LEARNER_B}
    with client_for(world, advisor, subjects) as client:
        first = client.post(
            MESSAGES,
            json={**brief_payload(learning_topic="first-user-topic"), "message": "First user"},
            headers={"Authorization": f"Bearer {TOKEN_A}"},
        )
        first_meta = sse(first.text)[0][1]
        second = client.post(
            MESSAGES,
            json={
                **brief_payload(learning_topic="second-user-topic"),
                "message": "Second user",
                "conversation_id": first_meta["conversation_id"],
            },
            headers={"Authorization": f"Bearer {TOKEN_B}"},
        )

    assert first.status_code == 200 and second.status_code == 200
    second_events = sse(second.text)
    assert second_events[-1][1]["advisor"]
    assert first_meta["conversation_id"] != sse(second.text)[0][1]["conversation_id"]
    assert [call[0] for call in advisor.calls] == [LEARNER_A, LEARNER_B]
    assert [call[1].learning_topic for call in advisor.calls] == ["first-user-topic", "second-user-topic"]
    assert "first-user-topic" not in json.dumps(second_events[-1][1])


def test_anonymous_request_remains_allowed_with_advisor_brief() -> None:
    world = build_world()
    advisor = RecordingAdvisor()
    with client_for(world, advisor) as client:
        response = client.post(MESSAGES, json={**brief_payload(), "message": "Anonymous learner"})

    assert response.status_code == 200
    assert advisor.calls[0][0] == ANONYMOUS
