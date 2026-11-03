"""Assistant routes (paid-access task 14.9): ``POST /api/assistant/messages`` (SSE) and ``POST /api/support``.

The app holds the assistant router, the real service from
``tests/assistant/service_fakes.py`` (scripted LLM, in-memory stores) and an
Access_Gate whose Bearer tokens map to fixed Subjects. Requirements: 7.8,
24.7, 25.10, 26.5, 26.7, 27.1-27.4, 27.7, 27.8, 27.9.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from decimal import Decimal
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
from ddi_ai.assistant.response import parse
from ddi_ai.assistant.service import RateLimits
from ddi_ai.billing.caps import period_key
from ddi_ai.security.errors import install_error_handlers
from tests.assistant.service_fakes import REPLY, World, build_world

MESSAGES = assistant_routes.MESSAGES_PATH
SUPPORT = assistant_routes.SUPPORT_PATH
USER = Subject(user_id="5d0c7a52-3a0f-4f43-9d0e-8a6b1c2d3e4f", role="student", email_verified=True)
TOKEN = "user-token"


class TokenGate(Gate):
    """Access_Gate whose Bearer tokens map to fixed Subjects (the real enforce() runs)."""

    def __init__(self, subjects: dict[str, Subject]) -> None:
        super().__init__(verifier=None, accounts=None)  # type: ignore[arg-type]
        self.subjects = subjects

    async def subject_for(self, conn: HTTPConnection) -> Subject:
        token = bearer_token(conn)
        return self.subjects.get(token, ANONYMOUS) if token else ANONYMOUS


def build_app(world: World | None) -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)
    app.add_exception_handler(AccessDenied, access_denied_handler)
    app.include_router(assistant_routes.router)
    app.state.access_gate = TokenGate({TOKEN: USER})
    if world is not None:
        app.state.assistant_service = world.service
        app.state.support_handoff = world.handoff
        app.state.assistant_conversations = world.log
    return app


def client_for(world: World | None) -> TestClient:
    return TestClient(build_app(world), base_url="https://testserver")


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.fixture
def client(world: World) -> Iterator[TestClient]:
    with client_for(world) as c:
        yield c


def sse(text: str) -> list[tuple[str, Any]]:
    events = []
    for block in text.strip().split("\n\n"):
        name_line, data_line = block.split("\n")
        events.append((name_line.removeprefix("event: "), json.loads(data_line.removeprefix("data: "))))
    return events


def spend(world: World, kind: str, scope_id: str) -> Decimal:
    return asyncio.run(world.usage.get(kind, scope_id, period_key(kind, world.clock()))).usd


# ------------------------------------------------------------------ registration


def test_routes_are_in_routers_with_explicit_policies() -> None:
    assert assistant_routes.router in ROUTERS
    paths = {route.path for route in assistant_routes.router.routes}  # type: ignore[attr-defined]
    assert paths == {MESSAGES, SUPPORT}
    assert check_route_policies(assistant_routes.router) == []  # exactly one Policy each (Req 7.8)


# ------------------------------------------------------------------ messages


def test_message_streams_sse_ending_in_done(client: TestClient) -> None:
    r = client.post(MESSAGES, json={"message": "How do I start?"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-store"
    events = sse(r.text)
    assert events[0][0] == "meta" and events[-1][0] == "done"
    assert any(name == "token" for name, _ in events)
    assert parse(json.dumps(events[-1][1])) == parse(REPLY)


def test_empty_message_is_422_and_not_counted() -> None:
    world = build_world(rate_limits=RateLimits(anon_per_min=1))
    with client_for(world) as client:
        r = client.post(MESSAGES, json={"message": "   "})
        assert r.status_code == 422 and r.json()["error"] == "message_empty"
        assert client.post(MESSAGES, json={"message": "hi"}).status_code == 200
    assert world.llm.calls and len(world.llm.calls) == 1


def test_rate_limit_answers_429_with_retry_after() -> None:
    world = build_world(rate_limits=RateLimits(anon_per_min=1))
    with client_for(world) as client:
        assert client.post(MESSAGES, json={"message": "one"}).status_code == 200
        r = client.post(MESSAGES, json={"message": "two"})
    assert r.status_code == 429, r.text
    body = r.json()
    assert body["error"] == "assistant_rate_limited" and body["support_handoff"] is True
    assert r.headers["retry-after"] == "60" and body["available_at"].endswith("Z")


def test_cap_reached_refuses_without_calling_the_llm(world: World) -> None:
    asyncio.run(world.caps.record_assistant(Decimal("0.10"), ip_key=world.ip_key("testclient")))
    with client_for(world) as client:
        r = client.post(MESSAGES, json={"message": "Hello"})
    assert r.status_code == 429 and r.json()["error"] == "assistant_cap_reached"
    assert r.json()["available_at"] == "2026-03-03T00:00:00Z"
    assert world.llm.calls == []


def test_signed_in_cost_is_recorded_against_the_user(client: TestClient, world: World) -> None:
    r = client.post(MESSAGES, json={"message": "How do I start?"}, headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200
    meta = sse(r.text)[0][1]
    assert "conversation_token" not in meta  # owned by the user id
    assert spend(world, "asst_user", str(USER.user_id)) == Decimal("0.001235")


def test_no_service_answers_503() -> None:
    with client_for(None) as client:
        r = client.post(MESSAGES, json={"message": "Hello"})
        assert r.status_code == 503 and r.json()["error"] == "assistant_unavailable"
        assert client.post(SUPPORT, json={"contact_email": "a@b.org", "message": "x"}).status_code == 503


# ------------------------------------------------------------------ support


def test_support_attaches_the_transcript_only_with_consent(client: TestClient, world: World) -> None:
    meta = sse(client.post(MESSAGES, json={"message": "How do I start?"}).text)[0][1]
    form = {
        "contact_email": "me@example.org",
        "message": "Please help",
        "conversation_id": meta["conversation_id"],
        "conversation_token": meta["conversation_token"],
    }
    r = client.post(SUPPORT, json=form)
    assert r.status_code == 201 and r.json()["status"] == "sent"
    assert r.json()["transcript_attached"] is False

    r = client.post(SUPPORT, json={**form, "attach_transcript": True})
    assert r.status_code == 201 and r.json()["transcript_attached"] is True
    first, second = world.support_store.records
    assert first.transcript_ct is None and second.transcript_ct is not None


def test_support_rejects_an_invalid_form(client: TestClient) -> None:
    r = client.post(SUPPORT, json={"contact_email": "not-an-email", "message": "  "})
    assert r.status_code == 422
    assert {f["name"] for f in r.json()["fields"]} == {"contact_email", "message"}
