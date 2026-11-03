"""Support_Handoff: the contact-support form (task 14.9; Req 27.7, 27.8, 27.10).

The form has a contact email, a message and a transcript consent checkbox that
is unticked by default (:attr:`SupportForm.attach_transcript` defaults to
``False``). On submission:

* the contact email and message are encrypted under the ``support`` data key
  (AAD ``support_requests.<column>.<request id>``);
* the conversation transcript is attached only when the consent box is ticked
  *and* the conversation belongs to the caller (user id for a valid Session, or
  the anonymous conversation token). Without consent the conversation is not
  even read. The transcript is built from the stored, already redacted
  messages, redacted again, and encrypted under the ``assistant`` data key;
* one ``support_requests`` row is written. ``transcript_consent`` records the
  checkbox state; the table CHECK refuses a transcript without consent.

Errors: :class:`SupportFormError` (422, the UI keeps the values),
:class:`SupportRateLimited` (429) and anything else from the store (the route
answers 503 "not sent" so the user can retry, Req 27.10).

Delivery to the support inbox (``assistant.support.email``) is an optional
``notify`` callback; it runs after the row is stored and its failure is logged,
not reported, because the request is already recorded.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

from ddi_ai.access.model import Subject
from ddi_ai.assistant.context import has_valid_session
from ddi_ai.assistant.service import ASSISTANT_CATEGORY, ConversationLog, conversation_owner
from ddi_ai.security.crypto import aad
from ddi_ai.security.redactor import redact_text

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.security.crypto import Envelope
    from ddi_ai.security.ratelimit import RateLimiter

logger = logging.getLogger(__name__)

__all__ = [
    "SUPPORT_CATEGORY",
    "SUPPORT_MESSAGE_MAX",
    "InMemorySupportStore",
    "SqlSupportStore",
    "SupportForm",
    "SupportFormError",
    "SupportHandoff",
    "SupportRateLimited",
    "SupportReceipt",
    "SupportRecord",
    "SupportStore",
]

SUPPORT_CATEGORY = "support"
SUPPORT_MESSAGE_MAX = 5000
EMAIL_MAX = 254
SUPPORT_PER_HOUR = 5
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s.]{2,}$")
_HOUR_S = 3600.0


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class SupportForm:
    contact_email: str
    message: str
    attach_transcript: bool = False  # the consent checkbox, unticked by default (Req 27.7)
    conversation_id: str | None = None
    conversation_token: str | None = None


@dataclass(frozen=True)
class SupportRecord:
    """One ``support_requests`` row (ciphertext only)."""

    id: str
    user_id: str | None
    contact_email_ct: bytes
    message_ct: bytes
    transcript_consent: bool
    transcript_ct: bytes | None
    created_at: datetime


@dataclass(frozen=True)
class SupportReceipt:
    request_id: str
    transcript_attached: bool


class SupportFormError(ValueError):
    """Invalid form values; ``fields`` maps field name -> rule."""

    def __init__(self, fields: dict[str, str]) -> None:
        self.fields = fields
        super().__init__("invalid support form: " + ", ".join(f"{k} ({v})" for k, v in fields.items()))


class SupportRateLimited(Exception):
    def __init__(self, retry_after_s: float) -> None:
        self.retry_after_s = retry_after_s
        super().__init__("too many support requests")


class SupportStore(Protocol):
    async def add(self, record: SupportRecord) -> None: ...


class InMemorySupportStore:
    def __init__(self) -> None:
        self.records: list[SupportRecord] = []

    async def add(self, record: SupportRecord) -> None:
        if record.transcript_ct is not None and not record.transcript_consent:
            raise ValueError("transcript requires consent")  # same rule as the table CHECK
        self.records.append(record)


class SqlSupportStore:
    """``support_requests`` over PostgreSQL."""

    def __init__(self, sessionmaker: Callable[[], Any] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    async def add(self, record: SupportRecord) -> None:
        from ddi_ai.db.tables import SupportRequest

        row = SupportRequest(
            id=uuid.UUID(record.id),
            user_id=uuid.UUID(record.user_id) if record.user_id is not None else None,
            contact_email_ct=record.contact_email_ct,
            message_ct=record.message_ct,
            transcript_consent=record.transcript_consent,
            transcript_ct=record.transcript_ct,
            created_at=record.created_at,
        )
        async with self._maker()() as session, session.begin():
            session.add(row)


def validate_form(form: SupportForm) -> dict[str, str]:
    errors: dict[str, str] = {}
    email = form.contact_email.strip() if isinstance(form.contact_email, str) else ""
    if not email:
        errors["contact_email"] = "required"
    elif len(email) > EMAIL_MAX or not _EMAIL_RE.fullmatch(email):
        errors["contact_email"] = "email"
    message = form.message.strip() if isinstance(form.message, str) else ""
    if not message:
        errors["message"] = "required"
    elif len(message) > SUPPORT_MESSAGE_MAX:
        errors["message"] = "max_length"
    if type(form.attach_transcript) is not bool:
        errors["attach_transcript"] = "boolean"
    return errors


class SupportHandoff:
    """Stores Support_Handoff requests (see module docstring)."""

    def __init__(
        self,
        store: SupportStore,
        envelope: Envelope,
        conversations: ConversationLog | None = None,
        *,
        limiter: RateLimiter | None = None,
        per_hour: int = SUPPORT_PER_HOUR,
        notify: Callable[[SupportRecord], Awaitable[None]] | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.store = store
        self.envelope = envelope
        self.conversations = conversations
        self.limiter = limiter
        self.per_hour = per_hour
        self.notify = notify
        self.clock = clock

    async def _transcript(self, subject: Subject, form: SupportForm) -> str | None:
        if self.conversations is None or not form.conversation_id:
            return None
        owner = conversation_owner(subject, form.conversation_token)
        if owner is None:
            return None
        conversation = await self.conversations.read_owned(form.conversation_id, owner)
        if conversation is None or not conversation.messages:
            return None
        return redact_text(conversation.transcript())

    async def submit(self, subject: Subject, form: SupportForm, *, ip: str | None = None) -> SupportReceipt:
        errors = validate_form(form)
        if errors:
            raise SupportFormError(errors)
        user_id = str(subject.user_id) if has_valid_session(subject) else None
        if self.limiter is not None:
            key = f"support:user:{user_id}" if user_id else f"support:ip:{ip or 'unknown'}"
            retry = self.limiter.hit(key, self.per_hour, _HOUR_S)
            if retry is not None:
                raise SupportRateLimited(retry)

        request_id = str(uuid.uuid4())
        consent = form.attach_transcript is True
        # Req 27.8: the conversation is read only when the box is ticked.
        transcript = await self._transcript(subject, form) if consent else None
        transcript_ct = (
            self.envelope.encrypt(ASSISTANT_CATEGORY, transcript, aad("support_requests", "transcript_ct", request_id))
            if transcript
            else None
        )
        record = SupportRecord(
            id=request_id,
            user_id=user_id,
            contact_email_ct=self.envelope.encrypt(
                SUPPORT_CATEGORY, form.contact_email.strip(), aad("support_requests", "contact_email_ct", request_id)
            ),
            message_ct=self.envelope.encrypt(
                SUPPORT_CATEGORY, form.message.strip(), aad("support_requests", "message_ct", request_id)
            ),
            transcript_consent=consent,
            transcript_ct=transcript_ct,
            created_at=self.clock(),
        )
        await self.store.add(record)
        if self.notify is not None:
            try:
                await self.notify(record)
            except Exception as exc:  # noqa: BLE001 - the request is already recorded
                logger.error("support: notification failed (%s)", type(exc).__name__)
        return SupportReceipt(request_id, transcript_ct is not None)
