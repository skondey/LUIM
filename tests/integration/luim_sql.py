"""Helpers for the branding and learning SQL store integration tests (luim task 5.8; not collected).

Rows are committed to the session's throwaway database (``migrated_db_url``), so each test
deletes its own users with :func:`tests.integration.sql_auth.delete_users`; the CASCADE from
``users`` removes their branding and learning rows.
"""

from __future__ import annotations

import asyncio
import io
import json
import uuid
import zipfile
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, TypeVar

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from ddi_ai.db.tables import User
from ddi_ai.privacy.export import AssetReader, ExportRequest, SqlExportDataSource, build_archive
from ddi_ai.security.crypto import Envelope, aad, blind_index
from tests.integration.sql_auth import INDEX_KEY, KEK, make_engine, make_sessionmaker

T = TypeVar("T")


def make_envelope() -> Envelope:
    """The platform Envelope with the ``email`` and ``profile`` data keys."""
    envelope = Envelope(KEK)
    for category in ("email", "profile"):
        envelope.create_data_key(category)
    return envelope


async def new_user(sessionmaker: async_sessionmaker, envelope: Envelope) -> uuid.UUID:
    """A Learner row with an encrypted address (no plaintext email since migration 0011)."""
    uid = uuid.uuid4()
    address = f"luim-{uid.hex}@example.com"
    async with sessionmaker() as session, session.begin():
        await session.execute(
            insert(User.__table__).values(
                id=uid,
                email_hmac=blind_index(address, INDEX_KEY),
                email_ct=envelope.encrypt("email", address, aad("users", "email_ct", uid)),
                password_hash="x",
                role="student",
            )
        )
    return uid


async def export_files(
    sessionmaker: async_sessionmaker,
    envelope: Envelope,
    user_id: uuid.UUID,
    *,
    brand_assets: AssetReader | None = None,
) -> dict[str, bytes]:
    """The user's export archive, built from :class:`SqlExportDataSource`, as ``name -> bytes``."""
    now = datetime.now(UTC)
    data = await SqlExportDataSource(sessionmaker).collect(user_id)
    request = ExportRequest(id=uuid.uuid4(), user_id=user_id, status="in_progress", requested_at=now)
    archive, _stats = build_archive(data, envelope, request=request, generated_at=now, brand_assets=brand_assets)
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def json_file(files: dict[str, bytes], name: str) -> Any:
    return json.loads(files[name])


def run(coro: Coroutine[Any, Any, T]) -> T:
    """Run ``coro`` on a SelectorEventLoop. psycopg's async mode cannot use the Windows ProactorEventLoop.

    The store tests are sync functions that call this, so the suite's pytest-asyncio loop policy
    is not involved, and the loop is closed after each test.
    """
    loop = asyncio.SelectorEventLoop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@asynccontextmanager
async def store_sessionmaker(db_url: str) -> AsyncIterator[async_sessionmaker]:
    """A sessionmaker on the throwaway database. NullPool: every concurrent call gets its own connection."""
    engine = make_engine(db_url, pooled=False)
    try:
        yield make_sessionmaker(engine)
    finally:
        await engine.dispose()
