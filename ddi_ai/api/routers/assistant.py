"""Assistant and Support_Handoff routes (paid-access task 14.9).

Routes
    ============================  ======  ===================================================
    ``POST /api/assistant/messages``  public  one message -> ``text/event-stream`` of ``meta``,
                                              ``token``*, then ``done`` or ``fallback``
                                              (:mod:`ddi_ai.assistant.service`)
    ``POST /api/support``             public  Support_Handoff form (:mod:`ddi_ai.assistant.handoff`)
    ============================  ======  ===================================================

Both are public with an optional Subject (``require(PUBLIC)``): a valid Bearer
token makes the caller signed in, a missing, invalid or revoked one makes the
caller anonymous (Req 26.7). The user id is never taken from the request body.

Refusals before streaming are JSON: 422 (empty or too long, not counted), 429
(rate limit or cost cap, with ``available_at`` and ``Retry-After``) and 503
``assistant_unavailable`` (Req 24.7). Every one except 422 sets
``support_handoff: true``.

Dependencies on ``app.state``: ``assistant_service`` (:class:`AssistantService`),
``support_handoff`` (:class:`SupportHandoff`) and ``assistant_conversations``
(:class:`~ddi_ai.assistant.service.ConversationReader`, for Admin reads). They
are built by :func:`ddi_ai.api.wiring.startup`; without them the routes answer 503.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from ddi_ai.access.gate import require
from ddi_ai.access.model import Subject
from ddi_ai.access.registry import PUBLIC
from ddi_ai.advisor.brief import CourseBrief
from ddi_ai.advisor.service import AdvisorService, AdvisorTurn
from ddi_ai.api.routers.auth import client_ip
from ddi_ai.assistant.handoff import SupportForm, SupportFormError, SupportHandoff, SupportRateLimited
from ddi_ai.assistant.service import UNAVAILABLE_MESSAGE, AssistantService, Refusal, ServerEvent, encode_sse


logger = logging.getLogger(__name__)

router = APIRouter(tags=["assistant"])

MESSAGES_PATH = "/api/assistant/messages"
SUPPORT_PATH = "/api/support"
SERVICE_STATE_ATTR = "assistant_service"
HANDOFF_STATE_ATTR = "support_handoff"
CONVERSATIONS_STATE_ATTR = "assistant_conversations"
ADVISOR_STATE_ATTR = "advisor_service"
NO_STORE = {"Cache-Control": "no-store"}
SSE_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
SUPPORT_NOT_SENT = "Your request was not sent. Please try again."
SUPPORT_SENT = "Your request was sent. Our support team will reply by email."

# Explicit Policies (Req 7.8): public, Subject optional.
MESSAGES_POLICY = PUBLIC
SUPPORT_POLICY = PUBLIC

# Hard request bounds; the configured assistant.max_message_chars (<= 10,000) is checked by the guard.
BODY_MESSAGE_MAX = 20_000


class AdvisorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brief: CourseBrief


class MessageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(max_length=BODY_MESSAGE_MAX)
    conversation_id: str | None = Field(default=None, max_length=64)
    conversation_token: str | None = Field(default=None, max_length=128)
    advisor: AdvisorBody | None = None


class SupportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contact_email: str = Field(max_length=320)
    message: str = Field(max_length=BODY_MESSAGE_MAX)
    attach_transcript: bool = False  # consent checkbox, unticked by default (Req 27.7)
    conversation_id: str | None = Field(default=None, max_length=64)
    conversation_token: str | None = Field(default=None, max_length=128)


def _json(status: int, body: dict[str, Any], headers: dict[str, str] | None = None) -> Response:
    return JSONResponse(body, status_code=status, headers={**NO_STORE, **(headers or {})})


def _assistant_unavailable() -> Response:
    return _json(503, {"error": "assistant_unavailable", "message": UNAVAILABLE_MESSAGE, "support_handoff": True})


def _advisor_metadata(turn: AdvisorTurn | Any) -> dict[str, Any]:
    """Return the public advisor fields without duplicating the assistant message."""
    if isinstance(turn, AdvisorTurn):
        payload = turn.to_dict()
    elif callable(getattr(turn, "to_dict", None)):
        payload = turn.to_dict()
    elif isinstance(turn, dict):
        payload = turn
    else:
        payload = {
            "next_slot": getattr(turn, "next_slot", None),
            "question": getattr(turn, "question", None),
            "recommendations": getattr(turn, "recommendations", ()),
        }
    return {
        "next_slot": payload.get("next_slot"),
        "question": payload.get("question"),
        "recommendations": payload.get("recommendations", []),
    }


async def _stream_with_advisor(
    events: AsyncIterator[ServerEvent], turn: AdvisorTurn | Any
) -> AsyncIterator[ServerEvent]:
    """Decorate the existing done event; all other Assistant events pass through unchanged."""
    advisor = _advisor_metadata(turn)
    async for event in events:
        if event.event != "done":
            yield event
            continue
        data = event.json()
        data["advisor"] = advisor
        yield ServerEvent("done", json.dumps(data, ensure_ascii=False))


async def _advisor_service(request: Request, assistant: AssistantService) -> Any:
    """Resolve the optional advisor service without changing the Assistant wiring.

    Production wiring can provide a service on ``app.state``. The fallback shares the
    Assistant's configured LLM adapter, its Org-names source and the app's public catalogue,
    so this route never creates another endpoint or another provider client.
    """
    configured = getattr(request.app.state, ADVISOR_STATE_ATTR, None)
    config = getattr(request.app.state, "config", None)
    if configured is not None:
        return configured, config

    from ddi_ai.config.loader import get_config

    if config is None:
        config = get_config()
    return AdvisorService(
        llm=getattr(assistant, "llm", None),
        catalogue=getattr(request.app.state, "catalogue", None),
        names=getattr(assistant, "names", None),
    ), config


@router.post(MESSAGES_PATH)
async def post_message(
    body: MessageBody,
    request: Request,
    subject: Subject = Depends(require(MESSAGES_POLICY)),
) -> Response:
    """Send one message; the reply streams as SSE (Req 24.7, 25.10, 27.1-27.5, 27.9, 28.5, 28.11)."""
    service = getattr(request.app.state, SERVICE_STATE_ATTR, None)
    if not isinstance(service, AssistantService):
        logger.error("no assistant service configured; refusing %s", request.url.path)
        return _assistant_unavailable()
    result = await service.prepare(
        subject,
        body.message,
        ip=client_ip(request),
        conversation_id=body.conversation_id,
        conversation_token=body.conversation_token,
    )
    if isinstance(result, Refusal):
        return _json(result.status, result.body(), result.headers())
    if body.advisor is None:
        return StreamingResponse(encode_sse(service.stream(result)), media_type="text/event-stream", headers=SSE_HEADERS)

    try:
        advisor, config = await _advisor_service(request, service)
        advisor_turn = await advisor.turn(subject, body.advisor.brief, body.message, config)
    except Exception as exc:  # noqa: BLE001 - advisor failures fail closed like Assistant provider failures
        logger.error("advisor turn failed (%s)", type(exc).__name__)
        return _assistant_unavailable()
    events = _stream_with_advisor(service.stream(result), advisor_turn)
    return StreamingResponse(encode_sse(events), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post(SUPPORT_PATH, status_code=201)
async def post_support(
    body: SupportBody,
    request: Request,
    subject: Subject = Depends(require(SUPPORT_POLICY)),
) -> Response:
    """Support_Handoff form; the transcript is attached only when ``attach_transcript`` is true (Req 27.8)."""
    handoff = getattr(request.app.state, HANDOFF_STATE_ATTR, None)
    if not isinstance(handoff, SupportHandoff):
        logger.error("no support handoff configured; refusing %s", request.url.path)
        return _json(503, {"error": "support_unavailable", "message": SUPPORT_NOT_SENT})
    form = SupportForm(
        contact_email=body.contact_email,
        message=body.message,
        attach_transcript=body.attach_transcript,
        conversation_id=body.conversation_id,
        conversation_token=body.conversation_token,
    )
    try:
        receipt = await handoff.submit(subject, form, ip=client_ip(request))
    except SupportFormError as exc:
        return _json(
            422,
            {
                "error": "invalid_support_form",
                "message": SUPPORT_NOT_SENT,
                "fields": [{"name": k, "rule": v} for k, v in exc.fields.items()],
            },
        )
    except SupportRateLimited as exc:
        retry = max(1, int(exc.retry_after_s + 0.999))
        return _json(
            429,
            {"error": "support_rate_limited", "message": "Too many requests. Try again later.", "retry_after_s": retry},
            {"Retry-After": str(retry)},
        )
    except Exception as exc:  # noqa: BLE001 - Req 27.10: report "not sent" so the user can retry
        logger.error("support request failed (%s)", type(exc).__name__)
        return _json(503, {"error": "support_unavailable", "message": SUPPORT_NOT_SENT})
    return _json(
        201,
        {
            "status": "sent",
            "message": SUPPORT_SENT,
            "request_id": receipt.request_id,
            "transcript_attached": receipt.transcript_attached,
        },
    )


__all__ = [
    "ADVISOR_STATE_ATTR",
    "CONVERSATIONS_STATE_ATTR",
    "HANDOFF_STATE_ATTR",
    "MESSAGES_PATH",
    "MESSAGES_POLICY",
    "SERVICE_STATE_ATTR",
    "SUPPORT_PATH",
    "SUPPORT_POLICY",
    "post_message",
    "post_support",
    "router",
]
