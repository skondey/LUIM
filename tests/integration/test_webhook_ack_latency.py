"""Webhook acknowledgement latency and processing after acknowledgement (task 27.2; Req 28.4, 28.10).

A validly signed ``checkout.session.completed`` event (header from
:func:`~ddi_ai.billing.webhooks.signature_header`) is posted to the real app
(:func:`ddi_ai.api.main.create_app` wrapped in :func:`~ddi_ai.api.main.secure_asgi`,
test profile) whose ``app.state.webhook_service`` is a :class:`WebhookService` over
:class:`SqlWebhookStore` on the throwaway migrated database.

The processor is deliberately slow: every attempt sleeps :data:`PROCESSING_DELAY_S`
(longer than the 5 s acknowledgement budget) before handling the event, and the
first attempt raises after the handler has written its review row and audit
entry. ``enqueue`` only puts the event id on a queue, like ``celery_enqueue``
sending ``billing.process_event``; a background task stands in for the Celery
worker and calls :meth:`WebhookService.process` with the task's retry schedule
(:data:`RETRY_COUNTDOWNS_S`, ``final_attempt`` on the last try).

Checks: 200 ``{"received": true}`` within 5 s with the event row committed and
unprocessed; then the first attempt fails (rolled back, counted, audited), the
retry succeeds, and the event is processed exactly once after acknowledgement and
within 60 s of receipt.

Skips when Postgres (``migrated_db_url``) is unreachable. Rows stay in the
throwaway database (the Audit_Log is append-only); event ids are unique per run.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, text

from ddi_ai.api.main import create_app, secure_asgi
from ddi_ai.api.routers.billing import WEBHOOK_PATH
from ddi_ai.billing.webhooks import (
    ACTION_EVENT_FAILED,
    ACTION_UNMATCHED,
    MAX_RETRIES,
    PAYLOAD_KEY_CATEGORY,
    PROVIDER_ID_KEY_CATEGORY,
    RETRY_COUNTDOWNS_S,
    SIGNATURE_HEADER,
    ProcessResult,
    SqlWebhookStore,
    WebhookService,
    signature_header,
)
from ddi_ai.config.loader import load_config
from ddi_ai.db.tables import BillingReviewItem, WebhookEvent
from ddi_ai.security.crypto import Envelope
from tests.integration.sql_auth import INDEX_KEY, KEK, make_engine, make_sessionmaker

pytestmark = pytest.mark.integration

WEBHOOK_SECRET = "whsec_" + "w" * 32
BASE_URL = "https://testserver"
ACK_DEADLINE_S = 5.0  # Req 28.4
PROCESSING_DEADLINE = timedelta(seconds=60)  # Req 28.10: retries run within 60 s of receipt
PROCESSING_DELAY_S = 6.0  # > ACK_DEADLINE_S: an inline processor could not acknowledge in time
FAILED_ATTEMPTS = 1


class InjectedProcessingFailure(Exception):
    """Raised by the first processing attempt."""


class SlowFlakyWebhookService(WebhookService):
    """The real service; its checkout handler is slow and fails the first ``failures`` attempts.

    The failure is raised after the real handler ran, so the attempt's review row
    and audit entry are in the transaction that must be rolled back.
    """

    def __init__(self, *, delay_s: float, failures: int, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.delay_s = delay_s
        self.failures_left = failures
        self.attempts_started = 0
        self.attempts_finished = 0

    async def _on_checkout(self, ctx: Any) -> ProcessResult:
        self.attempts_started += 1
        try:
            await asyncio.sleep(self.delay_s)
            result = await super()._on_checkout(ctx)
            if self.failures_left > 0:
                self.failures_left -= 1
                raise InjectedProcessingFailure()
            return result
        finally:
            self.attempts_finished += 1


async def process_with_retries(service: WebhookService, event_id: str, errors: list[str]) -> ProcessResult:
    """What ``billing.process_event`` does: retry on failure, ``final_attempt`` on the last try."""
    for retries in range(MAX_RETRIES + 1):
        final_attempt = retries >= MAX_RETRIES
        try:
            return await service.process(event_id, final_attempt=final_attempt)
        except Exception as exc:
            errors.append(type(exc).__name__)
            if final_attempt:
                raise
            await asyncio.sleep(RETRY_COUNTDOWNS_S[min(retries, len(RETRY_COUNTDOWNS_S) - 1)])
    raise AssertionError("unreachable")


@pytest_asyncio.fixture
async def sessionmaker(migrated_db_url: str) -> AsyncIterator:
    engine = make_engine(migrated_db_url, pooled=False)
    try:
        yield make_sessionmaker(engine)
    finally:
        await engine.dispose()


def checkout_event(event_id: str, purchase_id: uuid.UUID, created: int) -> bytes:
    # The purchase does not exist: processing lists the event for review (Req 9.10).
    return json.dumps(
        {
            "id": event_id,
            "object": "event",
            "type": "checkout.session.completed",
            "created": created,
            "data": {
                "object": {
                    "id": f"cs_test_{uuid.uuid4().hex}",
                    "object": "checkout.session",
                    "payment_status": "paid",
                    "client_reference_id": str(purchase_id),
                    "metadata": {"purchase_id": str(purchase_id)},
                }
            },
        }
    ).encode()


async def event_row(sessionmaker: Any, event_id: str) -> Any:
    events = WebhookEvent.__table__
    async with sessionmaker() as session:
        return (
            await session.execute(
                select(events.c.processed_at, events.c.attempts, events.c.last_error).where(
                    events.c.event_id == event_id
                )
            )
        ).one_or_none()


async def test_slow_processor_is_acknowledged_within_5s_and_processed_after_retry(sessionmaker) -> None:
    envelope = Envelope(KEK)
    for category in (PAYLOAD_KEY_CATEGORY, PROVIDER_ID_KEY_CATEGORY):
        envelope.create_data_key(category)
    queue: asyncio.Queue[str] = asyncio.Queue()
    service = SlowFlakyWebhookService(
        delay_s=PROCESSING_DELAY_S,
        failures=FAILED_ATTEMPTS,
        store=SqlWebhookStore(sessionmaker),
        envelope=envelope,
        webhook_secret=WEBHOOK_SECRET,
        plans=(),
        index_key=INDEX_KEY,
        enqueue=queue.put_nowait,  # returns None: receive() never waits for processing
    )
    app = create_app(load_config("test"))
    app.state.webhook_service = service

    errors: list[str] = []

    async def worker() -> ProcessResult:  # stands in for the Celery worker
        return await process_with_retries(service, await queue.get(), errors)

    event_id = f"evt_ack_{uuid.uuid4().hex}"
    purchase_id = uuid.uuid4()
    received_at = datetime.now(UTC)
    payload = checkout_event(event_id, purchase_id, int(received_at.timestamp()))
    headers = {
        SIGNATURE_HEADER: signature_header(WEBHOOK_SECRET, payload, int(received_at.timestamp())),
        "Content-Type": "application/json",
    }

    processing = asyncio.create_task(worker())
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=secure_asgi(app)), base_url=BASE_URL, timeout=30.0
        ) as client:
            started = time.perf_counter()
            response = await client.post(WEBHOOK_PATH, content=payload, headers=headers)
            ack_s = time.perf_counter() - started
        acked_at = datetime.now(UTC)

        # Req 28.4: acknowledged within 5 s although one attempt takes longer than that.
        assert response.status_code == 200, response.text
        assert response.json() == {"received": True}
        assert ack_s < ACK_DEADLINE_S, f"acknowledged after {ack_s:.2f} s"
        # Acknowledged after the durable store and before any processing finished.
        assert service.attempts_finished == 0
        stored = await event_row(sessionmaker, event_id)
        assert stored is not None, "event acknowledged without a committed row"
        assert stored.processed_at is None and stored.attempts == 0

        # Req 28.10: processed after acknowledgement, with a retry, within 60 s of receipt.
        async with asyncio.timeout(PROCESSING_DEADLINE.total_seconds()):
            result = await processing
    finally:
        if not processing.done():
            processing.cancel()
            await asyncio.gather(processing, return_exceptions=True)

    assert result.event_id == event_id and result.outcome == "unmatched"
    assert errors == ["InjectedProcessingFailure"] * FAILED_ATTEMPTS
    assert service.attempts_started == FAILED_ATTEMPTS + 1

    done = await event_row(sessionmaker, event_id)
    assert done.processed_at is not None
    assert acked_at <= done.processed_at <= received_at + PROCESSING_DEADLINE
    assert done.attempts == FAILED_ATTEMPTS  # only the failed attempt is counted
    assert done.last_error == "InjectedProcessingFailure"

    review = BillingReviewItem.__table__
    async with sessionmaker() as session:
        refs = (
            await session.execute(select(review.c.unmatched_ref).where(review.c.event_id == event_id))
        ).scalars().all()
        audit = (
            await session.execute(
                text("SELECT action, outcome, details FROM audit_log WHERE details->>'event_id' = :e ORDER BY seq"),
                {"e": event_id},
            )
        ).all()
    assert refs == [f"purchase:{purchase_id}"]
    # The failed attempt's unmatched entry was rolled back; its failure was audited separately.
    assert [(row.action, row.outcome) for row in audit] == [
        (ACTION_EVENT_FAILED, "failure"),
        (ACTION_UNMATCHED, "failure"),
    ]
    assert audit[0].details["error"] == "InjectedProcessingFailure"
    assert audit[0].details["final_attempt"] is False

    # Already processed: a further run (e.g. a redelivery's job) changes nothing.
    again = await service.process(event_id)
    assert again.outcome == "already_processed"
    assert service.attempts_started == FAILED_ATTEMPTS + 1
