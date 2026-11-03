"""Payment_Provider customer id lookup for the hosted billing portal (Req 9.8).

The Customer Portal is opened for one customer id only: the one the verified
``checkout.session.completed`` webhook stored, encrypted, on the user's own
purchase (``purchases.customer_ct``, ``payment`` data key, associated data
``purchases.customer_ct.<purchase id>``). A user without such a purchase has no
customer id; the API then answers "no billing history" with a pricing link.

* :class:`SqlCustomerLookup` reads the user's most recently updated purchase that
  has a customer id and decrypts it.
* :class:`InMemoryCustomerIds` is the test / DB-less stand-in.

Customer ids are never logged.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from typing import Any, Protocol

from ddi_ai.security.crypto import aad

__all__ = ["CustomerLookup", "InMemoryCustomerIds", "SqlCustomerLookup"]

PROVIDER_ID_KEY_CATEGORY = "payment"  # same as ddi_ai.billing.webhooks.PROVIDER_ID_KEY_CATEGORY


class CustomerLookup(Protocol):
    async def customer_id(self, user_id: str) -> str | None:
        """The user's Payment_Provider customer id, or ``None`` when they have none."""
        ...


def _parse_uuid(value: object) -> uuid.UUID | None:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


class InMemoryCustomerIds:
    """In-memory :class:`CustomerLookup`."""

    def __init__(self) -> None:
        self._ids: dict[uuid.UUID, str] = {}
        self._lock = threading.Lock()

    def set(self, user_id: object, customer_id: str) -> None:
        uid = _parse_uuid(user_id)
        if uid is None:
            raise ValueError("user_id must be a UUID")
        with self._lock:
            self._ids[uid] = customer_id

    async def customer_id(self, user_id: str) -> str | None:
        uid = _parse_uuid(user_id)
        if uid is None:
            return None
        with self._lock:
            return self._ids.get(uid)


class SqlCustomerLookup:
    """:class:`CustomerLookup` over ``purchases.customer_ct`` (PostgreSQL)."""

    def __init__(
        self,
        envelope: Any,
        sessionmaker: Callable[[], Any] | None = None,
        *,
        category: str = PROVIDER_ID_KEY_CATEGORY,
    ) -> None:
        self.envelope = envelope
        self._sessionmaker = sessionmaker
        self.category = category

    def __repr__(self) -> str:
        return f"SqlCustomerLookup(category={self.category!r})"

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    async def customer_id(self, user_id: str) -> str | None:
        from sqlalchemy import select

        from ddi_ai.db.tables import Purchase

        uid = _parse_uuid(user_id)
        if uid is None:
            return None
        t = Purchase.__table__
        async with self._maker()() as session:
            row = (
                await session.execute(
                    select(t.c.id, t.c.customer_ct)
                    .where(t.c.user_id == uid, t.c.customer_ct.is_not(None))
                    .order_by(t.c.updated_at.desc())
                    .limit(1)
                )
            ).first()
        if row is None:
            return None
        purchase_id, ciphertext = row[0], bytes(row[1])
        plain = self.envelope.decrypt(self.category, ciphertext, aad("purchases", "customer_ct", purchase_id))
        text = plain.decode("utf-8")
        return text or None
