"""503 ``voice_data_unavailable`` responses and their Audit_Log entries (Req 16.9).

:class:`~ddi_ai.voice_engine.encryption.VoiceDataUnavailable` is raised by the
voice vault (recordings) and the voice profile store (embeddings) when the
``voice`` key is missing or decryption fails, always before anything is
written. :func:`install_voice_data_handler` registers one handler for it that

* appends an Audit_Log entry ``voice.data_unavailable`` / ``failure`` with the
  operation, the reason (``key_unavailable`` | ``decrypt_failed``), the target
  (profile id or storage key) and the caller (from the error, the request's
  bound :class:`VoiceVault`, or the Access_Gate Subject; else anonymous);
* answers ``503 {"error": "voice_data_unavailable", "message": ...}``.

The audit sink is ``app.state.voice_audit`` (an async ``append(AuditEntry)``,
e.g. ``InMemoryAuditStore().append`` in tests) or, by default, the Postgres
Audit_Log in its own transaction (the refused operation changed nothing, so
there is nothing to roll back). If the audit write fails the refusal still
stands and the failure is logged.
"""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from ddi_ai.security.audit import AuditEntry
from ddi_ai.security.errors import error_response
from ddi_ai.voice_engine.encryption import VOICE_DATA_UNAVAILABLE, VoiceDataUnavailable

logger = logging.getLogger(__name__)

VOICE_AUDIT_STATE_ATTR = "voice_audit"
MESSAGE = "Voice data is unavailable right now; nothing was changed. Try again later or contact support."

AuditAppend = Callable[[AuditEntry], Awaitable[Any]]


async def _sql_audit_append(entry: AuditEntry) -> None:
    from ddi_ai.db.session import get_async_sessionmaker
    from ddi_ai.security.audit import AuditLog

    async with get_async_sessionmaker()() as session, session.begin():
        await AuditLog().append(session, entry)


def _audit_sink(request: Request) -> AuditAppend:
    sink = getattr(request.app.state, VOICE_AUDIT_STATE_ATTR, None)
    return sink if sink is not None else _sql_audit_append


def _actor(request: Request, exc: VoiceDataUnavailable) -> str | None:
    if exc.actor_id:
        return exc.actor_id
    vault = getattr(request.state, "voice_vault", None)
    if getattr(vault, "actor_id", None):
        return vault.actor_id  # type: ignore[union-attr]
    try:
        from ddi_ai.access.gate import current_subject

        return current_subject(request).user_id
    except Exception:  # noqa: BLE001 - no Subject on this request
        return None


def _source_ip(request: Request) -> str | None:
    host = request.client.host if request.client else None
    try:
        return str(ipaddress.ip_address(host)) if host else None
    except ValueError:  # e.g. "testclient"
        return None


async def voice_data_unavailable_handler(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, VoiceDataUnavailable)
    try:
        await _audit_sink(request)(exc.audit_entry(_actor(request, exc), source_ip=_source_ip(request)))
    except Exception as audit_exc:  # noqa: BLE001 - the refusal stands either way
        logger.error(
            "voice_data_unavailable refusal could not be audited (%s): operation=%s reason=%s",
            type(audit_exc).__name__, exc.operation, exc.reason,
        )
    logger.warning(
        "voice data unavailable: operation=%s reason=%s target=%s", exc.operation, exc.reason, exc.target
    )
    return error_response(503, VOICE_DATA_UNAVAILABLE, MESSAGE)


def install_voice_data_handler(app: FastAPI) -> None:
    app.add_exception_handler(VoiceDataUnavailable, voice_data_unavailable_handler)


__all__ = [
    "MESSAGE",
    "VOICE_AUDIT_STATE_ATTR",
    "install_voice_data_handler",
    "voice_data_unavailable_handler",
]
