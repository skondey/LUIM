"""``ddi security migrate-pii``: encrypt PII stored before encryption existed (task 3.9, Req 16.2, 16.3).

When to run
-----------
1. ``alembic upgrade 0010`` (migrations 0005-0010 add ``users.email_ct`` /
   ``email_hmac`` / ``display_name_ct`` and ``voice_profiles.embedding_ct``).
   Alembic never sees the KEK, so it encrypts nothing.
2. ``ddi security migrate-pii`` (spec name ``ddi-ai security migrate-pii``;
   ``--dry-run`` only counts). Needs ``DDI_DATA_KEK`` and ``DDI_INDEX_KEY``.
3. Verify: the summary's ``remaining`` counts are 0 (or run the command again
   with ``--dry-run``: every ``pending`` count is 0), and spot-check sign-in
   and voice playback.
4. ``alembic upgrade 0011`` drops ``users.email`` (it refuses while any row
   has ``email_ct IS NULL``).

What it does
------------
* ``users.email`` -> ``email_ct`` + ``email_hmac``, exactly like sign-up
  (:meth:`ddi_ai.accounts.service.AuthService.register`): the address is
  normalised with :func:`~ddi_ai.security.crypto.normalise_email`, encrypted
  under the ``email`` data key with AAD ``users.email_ct.<id>`` and indexed
  with :func:`~ddi_ai.security.crypto.blind_index`. Two legacy rows that
  normalise to the same address cannot share ``email_hmac`` (unique); the
  second is left unmigrated and counted as a conflict for manual resolution.
* A plaintext ``users.display_name`` column, if the database has one (the
  current schema does not), -> ``display_name_ct`` (``profile`` key, AAD
  ``users.display_name_ct.<id>``, trimmed like sign-up). The plaintext column
  is left for a dropping migration, like ``users.email``.
* Plaintext voice recordings under ``voice/profiles/`` and ``voice/uploads/``
  -> ``<key>.enc`` in the :class:`~ddi_ai.voice_engine.encryption.VoiceVault`
  layout. The plaintext file is deleted only after the encrypted copy has been
  written, read back and decrypted to the same bytes. An ``.enc`` twin left by
  an interrupted run is verified the same way; a twin that does not match is
  left alone with the plaintext and counted as ``needs review``.
* ``voice_profiles.embedding`` -> ``embedding_ct``
  (:class:`~ddi_ai.voice_engine.encryption.VoiceCipher`, verified by
  decryption), setting ``embedding`` to NULL in the same statement.
* Missing data keys (``email``, ``voice``, ``profile`` when needed) are created
  in ``encryption_keys`` (wrapped by the KEK), as
  :func:`~ddi_ai.accounts.bootstrap.load_bootstrap_envelope` does.

Resumable and idempotent: rows are read in id order in batches and every batch
is committed on its own; already migrated rows and files no longer match the
"pending" filters, so a re-run (after a failure or a second time) skips them
and changes nothing that is already done.

Output is counts only: never addresses, names, ids or storage paths.

The database and file access sit behind :class:`PiiStore`, :class:`KeyStore`
and :class:`~ddi_ai.storage.files.FileStorage`, so the logic is testable
without Postgres (tests/security/test_migrate_pii.py).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, TypeVar, runtime_checkable

from ddi_ai.accounts.service import EMAIL_CATEGORY, PROFILE_CATEGORY
from ddi_ai.security.crypto import Envelope, KeyUnavailableError, aad, blind_index, normalise_email
from ddi_ai.storage.files import FileStorage
from ddi_ai.voice_engine.encryption import (
    VOICE_CATEGORY,
    VoiceCipher,
    VoiceDataUnavailable,
    VoiceVault,
    encrypted_key,
    is_encrypted_key,
    plain_key,
)

__all__ = [
    "COL_DISPLAY_NAME",
    "COL_EMAIL",
    "COL_EMBEDDING",
    "DEFAULT_BATCH_SIZE",
    "REQUIRED_COLUMNS",
    "VOICE_PREFIXES",
    "CipherUpdate",
    "EmailUpdate",
    "EmbeddingRow",
    "KeyStore",
    "MigrationReport",
    "PiiMigrationError",
    "PiiStore",
    "PlainRow",
    "SqlKeyStore",
    "SqlPiiStore",
    "StepCounts",
    "VoiceFileCounts",
    "ensure_data_keys",
    "format_report",
    "migrate_pii",
    "required_categories",
    "run_from_config",
]

logger = logging.getLogger(__name__)

DEFAULT_BATCH_SIZE = 500

# Optional plaintext source columns ("table.column"); each step runs only when its column exists.
COL_EMAIL = "users.email"  # dropped by migration 0011
COL_DISPLAY_NAME = "users.display_name"  # not in the current schema
COL_EMBEDDING = "voice_profiles.embedding"  # dropped by migration 0010 when nothing is pending
OPTIONAL_COLUMNS = (COL_EMAIL, COL_DISPLAY_NAME, COL_EMBEDDING)
# Ciphertext targets added by migrations 0005 and 0010.
REQUIRED_COLUMNS = (
    "users.email_ct",
    "users.email_hmac",
    "users.display_name_ct",
    "voice_profiles.embedding_ct",
)

VOICE_PREFIXES = ("voice/profiles", "voice/uploads")
# Recording formats that may exist in plaintext (all current writers produce WAV).
RECORDING_SUFFIXES = (".wav", ".webm", ".ogg", ".opus", ".mp3", ".flac", ".m4a")

Step = Literal["emails", "display_names", "embeddings"]
FileOutcome = Literal["encrypted", "needs_review", "failed"]


class PiiMigrationError(RuntimeError):
    """The database is not ready for the migration (message names columns only)."""


# =================================================================== records


@dataclass(frozen=True)
class PlainRow:
    """A row id with its plaintext value (email or display name)."""

    id: uuid.UUID
    value: str = field(repr=False)


@dataclass(frozen=True)
class EmbeddingRow:
    id: uuid.UUID
    vector: tuple[float, ...] = field(repr=False)


@dataclass(frozen=True)
class EmailUpdate:
    id: uuid.UUID
    email_ct: bytes = field(repr=False)
    email_hmac: str = field(repr=False)


@dataclass(frozen=True)
class CipherUpdate:
    id: uuid.UUID
    ciphertext: bytes = field(repr=False)


# =================================================================== stores


@runtime_checkable
class PiiStore(Protocol):
    """Database side of the migration. Every ``save_*`` call is one committed transaction."""

    async def present_columns(self) -> frozenset[str]:
        """Which of :data:`OPTIONAL_COLUMNS` and :data:`REQUIRED_COLUMNS` exist (``table.column``)."""
        ...

    async def count_pending(self, step: Step) -> int: ...

    async def fetch_emails(self, after: uuid.UUID | None, limit: int) -> list[PlainRow]:
        """Rows with a plaintext email and ``email_ct`` or ``email_hmac`` NULL, ``id > after``, by id."""
        ...

    async def save_emails(self, updates: Sequence[EmailUpdate]) -> tuple[int, int]:
        """Set ``email_ct``/``email_hmac`` where still pending; ``(updated, conflicts)``.

        A conflict is an ``email_hmac`` already used by another row; that row is skipped.
        """
        ...

    async def fetch_display_names(self, after: uuid.UUID | None, limit: int) -> list[PlainRow]: ...

    async def save_display_names(self, updates: Sequence[CipherUpdate]) -> int: ...

    async def fetch_embeddings(self, after: uuid.UUID | None, limit: int) -> list[EmbeddingRow]:
        """Profiles with ``embedding`` set and ``embedding_ct`` NULL, ``id > after``, by id."""
        ...

    async def save_embeddings(self, updates: Sequence[CipherUpdate]) -> int:
        """Set ``embedding_ct`` and NULL ``embedding`` where ``embedding_ct`` is still NULL."""
        ...


@runtime_checkable
class KeyStore(Protocol):
    """``encryption_keys``: wrapped data keys by category."""

    async def load_wrapped(self, categories: Sequence[str]) -> dict[str, bytes]: ...

    async def insert_if_absent(self, category: str, wrapped: bytes, kek_version: int) -> None:
        """Store ``wrapped`` unless the category already has a key (never replaces one)."""
        ...


# =================================================================== report


@dataclass
class StepCounts:
    present: bool = True  # False: the plaintext source column does not exist
    pending: int = 0
    migrated: int = 0
    skipped: int = 0  # empty values after normalisation
    conflicts: int = 0  # emails only: blind index already used by another row
    remaining: int | None = None  # pending after the run (None in a dry run)


@dataclass
class VoiceFileCounts:
    present: bool = True  # False: no file storage given
    pending: int = 0  # plaintext recordings found
    encrypted: int = 0
    already_encrypted: int = 0  # .enc files without a plaintext twin
    needs_review: int = 0  # .enc twin exists but does not match the plaintext; both kept
    failed: int = 0  # written copy did not verify; plaintext kept


@dataclass
class MigrationReport:
    dry_run: bool = False
    keys_created: list[str] = field(default_factory=list)
    emails: StepCounts = field(default_factory=StepCounts)
    display_names: StepCounts = field(default_factory=StepCounts)
    voice_files: VoiceFileCounts = field(default_factory=VoiceFileCounts)
    embeddings: StepCounts = field(default_factory=StepCounts)

    @property
    def complete(self) -> bool:
        """Nothing left to migrate or review (a dry run is never complete)."""
        if self.dry_run:
            return False
        steps = (self.emails, self.display_names, self.embeddings)
        files = self.voice_files
        return all(not s.present or s.remaining == 0 for s in steps) and (
            not files.present or files.encrypted == files.pending
        )


def _step_line(name: str, counts: StepCounts, *, dry_run: bool, conflicts: bool = False) -> str:
    if not counts.present:
        return f"{name}: plaintext column not present, nothing to migrate"
    if dry_run:
        return f"{name}: pending {counts.pending}"
    parts = [f"pending {counts.pending}", f"migrated {counts.migrated}"]
    if conflicts:
        parts.append(f"conflicts {counts.conflicts}")
    parts.append(f"skipped (empty) {counts.skipped}")
    parts.append(f"remaining {counts.remaining}")
    return f"{name}: " + ", ".join(parts)


def format_report(report: MigrationReport) -> list[str]:
    """Summary lines: counts and data key category names only."""
    lines = ["migrate-pii dry run (nothing changed)" if report.dry_run else "migrate-pii finished"]
    if report.keys_created:
        lines.append("data keys created: " + ", ".join(sorted(report.keys_created)))
    lines.append(_step_line("emails", report.emails, dry_run=report.dry_run, conflicts=True))
    lines.append(_step_line("display names", report.display_names, dry_run=report.dry_run))
    files = report.voice_files
    if not files.present:
        lines.append("voice files: no file storage, skipped")
    elif report.dry_run:
        lines.append(f"voice files: pending {files.pending}, already encrypted {files.already_encrypted}")
    else:
        lines.append(
            f"voice files: pending {files.pending}, encrypted {files.encrypted}, "
            f"already encrypted {files.already_encrypted}, needs review {files.needs_review}, "
            f"failed {files.failed}"
        )
    lines.append(_step_line("embeddings", report.embeddings, dry_run=report.dry_run))
    if not report.dry_run:
        lines.append(
            "all done: verify, then apply migration 0011"
            if report.complete
            else "not complete: fix the items above and run again (finished work is skipped)"
        )
    return lines


# =================================================================== keys


def required_categories(columns: Iterable[str], *, voice_files: bool) -> list[str]:
    """Data key categories the migration will use for these source columns."""
    present = set(columns)
    out: list[str] = []
    if COL_EMAIL in present:
        out.append(EMAIL_CATEGORY)
    if COL_DISPLAY_NAME in present:
        out.append(PROFILE_CATEGORY)
    if voice_files or COL_EMBEDDING in present:
        out.append(VOICE_CATEGORY)
    return out


async def ensure_data_keys(
    kek: object, keys: KeyStore, categories: Sequence[str]
) -> tuple[Envelope, list[str]]:
    """Envelope with the stored DEKs of ``categories``; missing ones are created and stored.

    Returns the envelope and the categories created. Raises
    :class:`KeyUnavailableError` for a missing/short KEK and ``DecryptionError``
    if a stored key does not unwrap under it.
    """
    envelope = Envelope(kek, await keys.load_wrapped(categories))
    missing = [c for c in categories if not envelope.has_data_key(c)]
    if not missing:
        return envelope, []
    for category in missing:
        await keys.insert_if_absent(category, envelope.create_data_key(category), envelope.kek_version)
    # Reload: another process may have stored its key first (insert_if_absent kept that one).
    envelope = Envelope(kek, await keys.load_wrapped(categories))
    for category in categories:
        if not envelope.has_data_key(category):
            raise KeyUnavailableError(f"data key {category!r} could not be stored")
    logger.info("migrate-pii created data keys: %s", ", ".join(missing))
    return envelope, missing


# =================================================================== migration

R = TypeVar("R", PlainRow, EmbeddingRow)


async def _batches(
    fetch: Callable[[uuid.UUID | None, int], Awaitable[list[R]]], batch_size: int
) -> Any:
    after: uuid.UUID | None = None
    while True:
        rows = await fetch(after, batch_size)
        if not rows:
            return
        yield rows
        after = rows[-1].id


async def _migrate_emails(
    store: PiiStore, envelope: Envelope, index_key: object, batch_size: int, counts: StepCounts
) -> None:
    async for rows in _batches(store.fetch_emails, batch_size):
        updates: list[EmailUpdate] = []
        for row in rows:
            normalised = normalise_email(row.value) if isinstance(row.value, str) else ""
            if not normalised:
                counts.skipped += 1
                continue
            updates.append(
                EmailUpdate(
                    id=row.id,
                    email_ct=envelope.encrypt(EMAIL_CATEGORY, normalised, aad("users", "email_ct", row.id)),
                    email_hmac=blind_index(normalised, index_key),
                )
            )
        if updates:
            updated, conflicts = await store.save_emails(updates)
            counts.migrated += updated
            counts.conflicts += conflicts


async def _migrate_display_names(
    store: PiiStore, envelope: Envelope, batch_size: int, counts: StepCounts
) -> None:
    async for rows in _batches(store.fetch_display_names, batch_size):
        updates: list[CipherUpdate] = []
        for row in rows:
            name = row.value.strip() if isinstance(row.value, str) else ""
            if not name:
                counts.skipped += 1
                continue
            ct = envelope.encrypt(PROFILE_CATEGORY, name, aad("users", "display_name_ct", row.id))
            updates.append(CipherUpdate(row.id, ct))
        if updates:
            counts.migrated += await store.save_display_names(updates)


async def _migrate_embeddings(
    store: PiiStore, cipher: VoiceCipher, batch_size: int, counts: StepCounts
) -> None:
    async for rows in _batches(store.fetch_embeddings, batch_size):
        updates: list[CipherUpdate] = []
        for row in rows:
            vector = [float(x) for x in row.vector]
            ct = cipher.encrypt_embedding(row.id, vector)
            if cipher.decrypt_embedding(row.id, ct) != vector:  # pragma: no cover - AES-GCM round trip
                raise PiiMigrationError("an encrypted embedding did not verify; nothing in this batch was saved")
            updates.append(CipherUpdate(row.id, ct))
        if updates:
            counts.migrated += await store.save_embeddings(updates)


def _enc_matches(vault: VoiceVault, enc: str, data: bytes) -> bool:
    try:
        return vault.cipher.decrypt_recording(enc, vault.storage.read_bytes(enc)) == data
    except (VoiceDataUnavailable, FileNotFoundError):
        return False


def _encrypt_file(vault: VoiceVault, key: str) -> FileOutcome:
    """Encrypt one plaintext recording; delete the plaintext only after the copy verifies."""
    storage = vault.storage
    data = storage.read_bytes(key)
    enc = encrypted_key(key)
    if storage.exists(enc):  # left by an interrupted run (or a newer write): never overwrite it
        if not _enc_matches(vault, enc, data):
            return "needs_review"
    else:
        storage.save(enc, vault.cipher.encrypt_recording(key, data))
        if not _enc_matches(vault, enc, data):
            storage.delete(enc)  # our own unverifiable copy; the plaintext stays
            return "failed"
    storage.delete(key)
    return "encrypted"


def _is_recording(key: str) -> bool:
    return key.lower().endswith(RECORDING_SUFFIXES)


def _migrate_voice_files(
    vault: VoiceVault | None,
    storage: FileStorage,
    prefixes: Sequence[str],
    counts: VoiceFileCounts,
    *,
    dry_run: bool,
) -> None:
    for prefix in prefixes:
        keys = storage.list(prefix)
        present = set(keys)
        for key in keys:
            if is_encrypted_key(key):
                if plain_key(key) not in present:
                    counts.already_encrypted += 1
                continue
            if not _is_recording(key):
                continue
            counts.pending += 1
            if dry_run or vault is None:
                continue
            outcome = _encrypt_file(vault, key)
            if outcome == "encrypted":
                counts.encrypted += 1
            elif outcome == "needs_review":
                counts.needs_review += 1
            else:
                counts.failed += 1


def _check_columns(columns: frozenset[str]) -> frozenset[str]:
    missing = [c for c in REQUIRED_COLUMNS if c not in columns]
    if missing:
        raise PiiMigrationError("missing columns " + ", ".join(missing) + "; run alembic upgrade 0010 first")
    return columns


async def migrate_pii(
    *,
    store: PiiStore,
    storage: FileStorage | None,
    envelope: Envelope | None,
    index_key: object | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    dry_run: bool = False,
    voice_prefixes: Sequence[str] = VOICE_PREFIXES,
) -> MigrationReport:
    """Encrypt every pending plaintext value; see the module docstring.

    ``envelope`` must hold the data keys of :func:`required_categories`
    (unused, may be None, in a dry run). ``index_key`` is the blind index key
    (default ``DDI_INDEX_KEY``). ``storage=None`` skips voice files. Errors
    propagate; everything committed before them stays and a re-run resumes.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    columns = _check_columns(await store.present_columns())
    report = MigrationReport(dry_run=dry_run)
    report.emails.present = COL_EMAIL in columns
    report.display_names.present = COL_DISPLAY_NAME in columns
    report.embeddings.present = COL_EMBEDDING in columns
    report.voice_files.present = storage is not None

    if not dry_run:
        if envelope is None:
            raise KeyUnavailableError("an envelope with the data keys is required unless dry_run")
        for category in required_categories(columns, voice_files=storage is not None):
            if not envelope.has_data_key(category):
                raise KeyUnavailableError(f"no data key loaded for category {category!r}")
        if report.emails.present:
            blind_index("probe@example.invalid", index_key)  # fail before any write if the index key is missing

    steps: list[tuple[StepCounts, Step]] = [
        (report.emails, "emails"),
        (report.display_names, "display_names"),
        (report.embeddings, "embeddings"),
    ]
    for counts, step in steps:
        if counts.present:
            counts.pending = await store.count_pending(step)

    if dry_run:
        if storage is not None:
            _migrate_voice_files(None, storage, voice_prefixes, report.voice_files, dry_run=True)
        return report

    assert envelope is not None
    if report.emails.present:
        await _migrate_emails(store, envelope, index_key, batch_size, report.emails)
    if report.display_names.present:
        await _migrate_display_names(store, envelope, batch_size, report.display_names)
    cipher = VoiceCipher(envelope)
    if storage is not None:
        _migrate_voice_files(VoiceVault(storage, cipher), storage, voice_prefixes, report.voice_files, dry_run=False)
    if report.embeddings.present:
        await _migrate_embeddings(store, cipher, batch_size, report.embeddings)

    for counts, step in steps:
        if counts.present:
            counts.remaining = await store.count_pending(step)
    return report


# =================================================================== SQL stores


def _users_table() -> Any:
    import sqlalchemy as sa

    # Lightweight table: the legacy ``email`` and ``display_name`` columns are not mapped in
    # ddi_ai.db.tables. Steps reading them only run when present_columns() reports them.
    return sa.table(
        "users",
        sa.column("id", sa.Uuid()),
        sa.column("email", sa.String()),
        sa.column("email_ct", sa.LargeBinary()),
        sa.column("email_hmac", sa.String()),
        sa.column("display_name", sa.String()),
        sa.column("display_name_ct", sa.LargeBinary()),
    )


def _profiles_table() -> Any:
    from ddi_ai.db.tables import VoiceProfile

    return VoiceProfile.__table__  # typed pgvector column for ``embedding``


class SqlPiiStore:
    """:class:`PiiStore` on Postgres; one transaction (commit) per ``save_*`` call."""

    def __init__(self, sessionmaker: Callable[[], Any]) -> None:
        self._maker = sessionmaker

    async def present_columns(self) -> frozenset[str]:
        from sqlalchemy import text

        wanted = set(OPTIONAL_COLUMNS) | set(REQUIRED_COLUMNS)
        async with self._maker() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT table_name, column_name FROM information_schema.columns "
                        "WHERE table_schema = current_schema() AND table_name IN ('users', 'voice_profiles')"
                    )
                )
            ).all()
        return frozenset(f"{t}.{c}" for t, c in rows if f"{t}.{c}" in wanted)

    @staticmethod
    def _pending(step: Step) -> tuple[Any, Any]:
        """(table, pending condition) of a step."""
        if step == "emails":
            u = _users_table()
            return u, u.c.email.is_not(None) & (u.c.email_ct.is_(None) | u.c.email_hmac.is_(None))
        if step == "display_names":
            u = _users_table()
            return u, u.c.display_name.is_not(None) & u.c.display_name_ct.is_(None)
        p = _profiles_table()
        return p, p.c.embedding.is_not(None) & p.c.embedding_ct.is_(None)

    async def count_pending(self, step: Step) -> int:
        from sqlalchemy import func, select

        table, condition = self._pending(step)
        async with self._maker() as session:
            return int((await session.execute(select(func.count()).select_from(table).where(condition))).scalar_one())

    async def _fetch(self, step: Step, value_column: str, after: uuid.UUID | None, limit: int) -> list[Any]:
        from sqlalchemy import select

        table, condition = self._pending(step)
        query = select(table.c.id, table.c[value_column]).where(condition)
        if after is not None:
            query = query.where(table.c.id > after)
        async with self._maker() as session:
            return list((await session.execute(query.order_by(table.c.id).limit(limit))).all())

    async def fetch_emails(self, after: uuid.UUID | None, limit: int) -> list[PlainRow]:
        return [PlainRow(r[0], r[1]) for r in await self._fetch("emails", "email", after, limit)]

    async def fetch_display_names(self, after: uuid.UUID | None, limit: int) -> list[PlainRow]:
        return [PlainRow(r[0], r[1]) for r in await self._fetch("display_names", "display_name", after, limit)]

    async def fetch_embeddings(self, after: uuid.UUID | None, limit: int) -> list[EmbeddingRow]:
        rows = await self._fetch("embeddings", "embedding", after, limit)
        return [EmbeddingRow(r[0], tuple(float(x) for x in r[1])) for r in rows]

    async def save_emails(self, updates: Sequence[EmailUpdate]) -> tuple[int, int]:
        from sqlalchemy import update
        from sqlalchemy.exc import IntegrityError

        u, pending = self._pending("emails")  # same table object in WHERE and SET (no extra FROM)
        updated = conflicts = 0
        async with self._maker() as session:
            for item in updates:
                try:
                    async with session.begin_nested():  # a duplicate blind index rolls back this row only
                        result = await session.execute(
                            update(u)
                            .where(u.c.id == item.id, pending)
                            .values(email_ct=item.email_ct, email_hmac=item.email_hmac)
                        )
                except IntegrityError:
                    conflicts += 1
                    continue
                updated += int(result.rowcount == 1)
            await session.commit()
        return updated, conflicts

    async def _save_ct(self, step: Step, values: Callable[[bytes], dict[str, Any]], updates: Sequence[CipherUpdate]) -> int:
        from sqlalchemy import update

        table, pending = self._pending(step)
        updated = 0
        async with self._maker() as session:
            for item in updates:
                result = await session.execute(
                    update(table).where(table.c.id == item.id, pending).values(**values(item.ciphertext))
                )
                updated += int(result.rowcount == 1)
            await session.commit()
        return updated

    async def save_display_names(self, updates: Sequence[CipherUpdate]) -> int:
        return await self._save_ct("display_names", lambda ct: {"display_name_ct": ct}, updates)

    async def save_embeddings(self, updates: Sequence[CipherUpdate]) -> int:
        return await self._save_ct("embeddings", lambda ct: {"embedding_ct": ct, "embedding": None}, updates)


class SqlKeyStore:
    """:class:`KeyStore` on ``encryption_keys`` (insert ``ON CONFLICT DO NOTHING``)."""

    def __init__(self, sessionmaker: Callable[[], Any]) -> None:
        self._maker = sessionmaker

    async def load_wrapped(self, categories: Sequence[str]) -> dict[str, bytes]:
        from sqlalchemy import select

        from ddi_ai.db.tables import EncryptionKey

        keys = EncryptionKey.__table__
        async with self._maker() as session:
            rows = (
                await session.execute(
                    select(keys.c.category, keys.c.wrapped_dek).where(keys.c.category.in_(list(categories)))
                )
            ).all()
        return {row[0]: bytes(row[1]) for row in rows}

    async def insert_if_absent(self, category: str, wrapped: bytes, kek_version: int) -> None:
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        from ddi_ai.db.tables import EncryptionKey

        keys = EncryptionKey.__table__
        async with self._maker() as session:
            await session.execute(
                pg_insert(keys)
                .values(category=category, wrapped_dek=wrapped, kek_version=kek_version)
                .on_conflict_do_nothing(index_elements=[keys.c.category])
            )
            await session.commit()


async def run_from_config(
    config: Any,
    *,
    dry_run: bool = False,
    batch_size: int = DEFAULT_BATCH_SIZE,
    storage: FileStorage | None = None,
    sessionmaker: Callable[[], Any] | None = None,
) -> MigrationReport:
    """Run against the configured database and file storage (``ddi security migrate-pii``).

    KEK ``secrets.ddi_data_kek``, index key ``secrets.ddi_index_key``. A dry
    run needs neither and creates no keys.
    """
    if sessionmaker is None:
        from ddi_ai.db.session import get_async_sessionmaker

        sessionmaker = get_async_sessionmaker()
    if storage is None:
        from ddi_ai.storage.files import get_storage

        storage = get_storage()
    store = SqlPiiStore(sessionmaker)
    secrets = getattr(config, "secrets", None)
    envelope: Envelope | None = None
    created: list[str] = []
    if not dry_run:
        columns = _check_columns(await store.present_columns())  # before creating any key
        categories = required_categories(columns, voice_files=True)
        envelope, created = await ensure_data_keys(
            getattr(secrets, "ddi_data_kek", None), SqlKeyStore(sessionmaker), categories
        )
    report = await migrate_pii(
        store=store,
        storage=storage,
        envelope=envelope,
        index_key=getattr(secrets, "ddi_index_key", None),
        batch_size=batch_size,
        dry_run=dry_run,
    )
    report.keys_created = created
    return report
