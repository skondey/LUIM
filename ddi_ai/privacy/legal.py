"""Legal documents, acceptances and consent records (paid-access task 13.7; Req 5.4, 21.6, 22.4-22.10).

Documents
    ``legal.documents`` (:class:`~ddi_ai.config.schema.LegalDocument`) lists every
    version of the terms of service, privacy policy and cookie policy with its
    ``effective_date``, markdown ``path`` (relative to the repo root) and
    ``requires_reacceptance`` flag. The version *in effect* for a type is the one
    with the latest ``effective_date`` not after today (UTC); on a tie the first
    listed wins, as in :func:`ddi_ai.accounts.service.current_legal_versions` and
    the Knowledge_Base loader. :meth:`LegalService.read` returns its text with
    version and effective date (Req 22.10).

Re-acceptance (Req 22.7, feeds ``Subject.needs_terms``)
    For ``terms`` and ``privacy`` (:data:`REACCEPT_TYPES`) the *baseline* is the
    latest in-effect version marked ``requires_reacceptance``. A user must accept
    again when none of the versions they accepted (``legal_acceptances``) has an
    ``effective_date`` on or after the baseline's. What they then accept is the
    version in effect, so a later version that supersedes the baseline also
    satisfies it. Without such a baseline nothing is pending and
    :meth:`LegalService.needs_terms` answers without reading the store, so the
    Access_Gate does no extra query per request unless re-acceptance is in force.
    The Gate (``Gate.terms``, wired in :func:`ddi_ai.api.wiring.build_gate`) calls
    it on every request; a store failure propagates and the Gate fails closed.

Acceptance (Req 5.4, 22.8)
    :meth:`LegalService.accept` takes ``(type, version)`` pairs. Each version must
    be the one in effect for its type (otherwise :class:`LegalVersionNotCurrent`,
    nothing is recorded). New pairs get a ``legal_acceptances`` row and one
    ``legal.accepted`` Audit_Log entry each (user id, document type, version and
    UTC acceptance time), in one transaction: an audit failure rolls the rows back
    (Req 20.8). A pair the user already accepted is not recorded again. The
    outcome says whether anything is still pending, and since the Gate reads the
    store on every request, access is restored from the next request on.

Cookie consent (Req 22.4-22.6)
    Only the refresh token, CSRF and consent-choice cookies exist by default.
    Where ``analytics.enabled``, :meth:`LegalService.record_cookie_consent` writes
    a ``privacy.cookie_consent`` Audit_Log entry per choice (``accept`` or
    ``reject``; a withdrawal is a ``reject``), for signed-in users and anonymous
    visitors alike. The choice itself lives in the consent cookie set by the SPA.

PII categories (Req 21.6)
    :func:`privacy_categories` is the privacy settings view: every Glossary PII
    category (:data:`ddi_ai.security.egress.PII_CATEGORIES`) with purpose and
    retention from ``docs/privacy/pii_inventory.yaml`` and the configured hours of
    its ``retention.*`` key.

Stores: :class:`InMemoryLegalAcceptanceStore` (tests; shares
:attr:`InMemoryAccountStore.legal` so sign-up acceptances count) and
:class:`SqlLegalAcceptanceStore` (``legal_acceptances``, migration 0005).
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from ddi_ai.config.schema import LEGAL_DOCUMENT_TYPES, REPO_ROOT, LegalDocument
from ddi_ai.security.audit import AuditEntry

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.accounts.service import InMemoryAccountStore
    from ddi_ai.config.schema import AppConfig

__all__ = [
    "ACTION_COOKIE_CONSENT",
    "ACTION_LEGAL_ACCEPTED",
    "COOKIE_CHOICES",
    "MAX_DOCUMENT_BYTES",
    "REACCEPT_TYPES",
    "AcceptOutcome",
    "InMemoryLegalAcceptanceStore",
    "LegalAcceptanceStore",
    "LegalDocumentNotFound",
    "LegalDocumentUnavailable",
    "LegalError",
    "LegalService",
    "LegalText",
    "LegalVersionNotCurrent",
    "SqlLegalAcceptanceStore",
    "document_view",
    "privacy_categories",
]

logger = logging.getLogger(__name__)

ACTION_LEGAL_ACCEPTED = "legal.accepted"
ACTION_COOKIE_CONSENT = "privacy.cookie_consent"
REACCEPT_TYPES: tuple[str, ...] = ("terms", "privacy")  # Req 22.7
COOKIE_CHOICES: tuple[str, ...] = ("accept", "reject")
MAX_DOCUMENT_BYTES = 1_000_000

CookieChoice = Literal["accept", "reject"]
Clock = Callable[[], datetime]
AuditSink = Callable[[AuditEntry], Awaitable[Any]]
EntryFactory = Callable[[str, str], AuditEntry]
Documents = Sequence[LegalDocument] | Callable[[], Sequence[LegalDocument] | None] | None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _uid(value: object) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _safe_ip(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


# ==================================================================== errors


class LegalError(Exception):
    """Base class; ``code`` and ``status`` are what the API returns, ``str()`` is the message."""

    code = "legal_error"
    status = 400
    message = "The request could not be processed."

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.message)


class LegalDocumentNotFound(LegalError):
    code = "legal_document_not_found"
    status = 404
    message = "No such legal document is in effect."


class LegalDocumentUnavailable(LegalError):
    code = "legal_document_unavailable"
    status = 503
    message = "The document is temporarily unavailable. Try again shortly."


class LegalVersionNotCurrent(LegalError):
    """An accepted version is not the one in effect (stale page, unknown type or version)."""

    code = "legal_version_not_current"
    status = 409
    message = "This version is no longer current. Reload the page and accept the current version."


# ==================================================================== views


@dataclass(frozen=True)
class LegalText:
    """A document in effect with its markdown text (Req 22.10)."""

    document: LegalDocument
    content: str

    def public(self) -> dict[str, Any]:
        return {**document_view(self.document), "content": self.content}


def document_view(doc: LegalDocument) -> dict[str, Any]:
    """Public fields of one version: type, version, effective date, page link, re-acceptance flag."""
    return {
        "type": doc.type,
        "version": doc.version,
        "effective_date": doc.effective_date.isoformat(),
        "url": f"/legal/{doc.type}",
        "requires_reacceptance": doc.requires_reacceptance,
    }


@dataclass(frozen=True)
class AcceptOutcome:
    """Result of :meth:`LegalService.accept`."""

    recorded: tuple[tuple[str, str], ...]
    already_accepted: tuple[tuple[str, str], ...]
    accepted_at: datetime
    pending: tuple[LegalDocument, ...] = field(default=())

    @property
    def needs_terms(self) -> bool:
        return bool(self.pending)

    def public(self) -> dict[str, Any]:
        def pairs(items: Iterable[tuple[str, str]]) -> list[dict[str, str]]:
            return [{"type": t, "version": v} for t, v in items]

        return {
            "recorded": pairs(self.recorded),
            "already_accepted": pairs(self.already_accepted),
            "accepted_at": self.accepted_at.isoformat(),
            "needs_terms": self.needs_terms,
            "pending": [document_view(d) for d in self.pending],
        }


# ==================================================================== stores


@runtime_checkable
class LegalAcceptanceStore(Protocol):
    """``legal_acceptances`` rows and the Audit_Log writes that go with them."""

    async def accepted(self, user_id: uuid.UUID) -> list[tuple[str, str]]:
        """Every ``(doc_type, version)`` the user accepted."""
        ...

    async def record(
        self, user_id: uuid.UUID, items: Sequence[tuple[str, str]], *, now: datetime, entry_for: EntryFactory
    ) -> list[tuple[str, str]]:
        """Insert the pairs not yet accepted, each with ``entry_for(type, version)`` in the same
        transaction; returns the inserted pairs. An audit failure applies nothing."""
        ...

    async def audit(self, entry: AuditEntry) -> None:
        """Append one Audit_Log entry (cookie consent)."""
        ...


class InMemoryLegalAcceptanceStore:
    """Per-process store (tests). With ``accounts`` the rows are :attr:`InMemoryAccountStore.legal`.

    ``audit`` is called before rows are added, so a failing write changes nothing.
    """

    def __init__(self, *, accounts: InMemoryAccountStore | None = None, audit: AuditSink | None = None) -> None:
        self.rows: list[tuple[uuid.UUID, str, str, datetime]] = accounts.legal if accounts is not None else []
        self.audit_sink = audit
        self._lock = asyncio.Lock()

    async def _write(self, entry: AuditEntry) -> None:
        if self.audit_sink is None:
            raise RuntimeError("InMemoryLegalAcceptanceStore needs an audit sink")
        await self.audit_sink(entry)

    async def accepted(self, user_id: uuid.UUID) -> list[tuple[str, str]]:
        return [(doc, version) for uid, doc, version, _ in self.rows if uid == user_id]

    async def record(
        self, user_id: uuid.UUID, items: Sequence[tuple[str, str]], *, now: datetime, entry_for: EntryFactory
    ) -> list[tuple[str, str]]:
        async with self._lock:
            have = set(await self.accepted(user_id))
            new = [item for item in dict.fromkeys(items) if item not in have]
            for doc_type, version in new:
                await self._write(entry_for(doc_type, version))
            self.rows.extend((user_id, doc_type, version, now) for doc_type, version in new)
            return new

    async def audit(self, entry: AuditEntry) -> None:
        await self._write(entry)


class SqlLegalAcceptanceStore:
    """``legal_acceptances`` in PostgreSQL; Audit_Log entries go into the same transaction."""

    def __init__(self, sessionmaker: Callable[[], Any] | None = None, *, audit_log: Any = None) -> None:
        self._sessionmaker = sessionmaker
        self._audit_log = audit_log

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    def _log(self) -> Any:
        if self._audit_log is None:
            from ddi_ai.security.audit import AuditLog

            self._audit_log = AuditLog()
        return self._audit_log

    @staticmethod
    def _table() -> Any:
        from ddi_ai.db.tables import LegalAcceptance

        return LegalAcceptance.__table__

    async def accepted(self, user_id: uuid.UUID) -> list[tuple[str, str]]:
        from sqlalchemy import select

        t = self._table()
        async with self._maker()() as session:
            rows = (await session.execute(select(t.c.doc_type, t.c.version).where(t.c.user_id == user_id))).all()
        return [(r[0], r[1]) for r in rows]

    async def record(
        self, user_id: uuid.UUID, items: Sequence[tuple[str, str]], *, now: datetime, entry_for: EntryFactory
    ) -> list[tuple[str, str]]:
        from sqlalchemy import insert, select

        t = self._table()
        async with self._maker()() as session, session.begin():
            rows = (await session.execute(select(t.c.doc_type, t.c.version).where(t.c.user_id == user_id))).all()
            have = {(r[0], r[1]) for r in rows}
            new = [item for item in dict.fromkeys(items) if item not in have]
            for doc_type, version in new:
                await session.execute(
                    insert(t).values(user_id=user_id, doc_type=doc_type, version=version, accepted_at=now)
                )
                await self._log().append(session, entry_for(doc_type, version))  # raises -> rolled back
        return new

    async def audit(self, entry: AuditEntry) -> None:
        async with self._maker()() as session, session.begin():
            await self._log().append(session, entry)


# ==================================================================== service


class LegalService:
    """Legal documents in effect, re-acceptance and acceptance records (see the module docstring).

    ``documents`` is a list or a callable returning one (``legal.documents``).
    ``store`` may be ``None`` (no database): documents are still served, while
    :meth:`needs_terms` is answered from the configuration alone only when no
    re-acceptance is in force, and acceptance raises :class:`RuntimeError`.
    """

    def __init__(
        self,
        documents: Documents,
        store: LegalAcceptanceStore | None,
        *,
        root: Path = REPO_ROOT,
        analytics_enabled: bool = False,
        clock: Clock = _utc_now,
    ) -> None:
        self._documents = documents
        self.store = store
        self.root = Path(root)
        self.analytics_enabled = bool(analytics_enabled)
        self.clock = clock

    @classmethod
    def from_config(cls, config: AppConfig, store: LegalAcceptanceStore | None, **kwargs: Any) -> LegalService:
        kwargs.setdefault("analytics_enabled", config.analytics.enabled)
        return cls(lambda: config.legal.documents, store, **kwargs)

    # ---------------------------------------------------------------- documents

    def documents(self) -> list[LegalDocument]:
        docs = self._documents() if callable(self._documents) else self._documents
        return list(docs or ())

    def now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return value.astimezone(UTC)

    def today(self) -> date:
        return self.now().date()

    def current(self, doc_type: str, today: date | None = None) -> LegalDocument | None:
        """The version of ``doc_type`` in effect on ``today`` (latest effective date, first listed on a tie)."""
        day = today or self.today()
        best: LegalDocument | None = None
        for doc in self.documents():
            if doc.type == doc_type and doc.effective_date <= day:
                if best is None or doc.effective_date > best.effective_date:
                    best = doc
        return best

    def current_documents(self, today: date | None = None) -> list[LegalDocument]:
        """The documents in effect, in :data:`LEGAL_DOCUMENT_TYPES` order (footer links, Req 22.10)."""
        day = today or self.today()
        return [doc for t in LEGAL_DOCUMENT_TYPES if (doc := self.current(t, day)) is not None]

    def read(self, doc_type: str, today: date | None = None) -> LegalText:
        """Text of the version in effect. Raises :class:`LegalDocumentNotFound` / :class:`LegalDocumentUnavailable`."""
        if doc_type not in LEGAL_DOCUMENT_TYPES:
            raise LegalDocumentNotFound()
        doc = self.current(doc_type, today)
        if doc is None:
            raise LegalDocumentNotFound()
        path = Path(doc.path)
        path = path if path.is_absolute() else self.root / path
        try:
            raw = path.read_bytes()
            if len(raw) > MAX_DOCUMENT_BYTES:
                raise ValueError("document too large")
            text = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            logger.error("legal document %s %s not readable (%s)", doc.type, doc.version, type(exc).__name__)
            raise LegalDocumentUnavailable() from None
        return LegalText(doc, text)

    # ---------------------------------------------------------------- re-acceptance

    def _baseline(self, doc_type: str, today: date) -> LegalDocument | None:
        best: LegalDocument | None = None
        for doc in self.documents():
            if doc.type == doc_type and doc.requires_reacceptance and doc.effective_date <= today:
                if best is None or doc.effective_date > best.effective_date:
                    best = doc
        return best

    def reacceptance_in_force(self, today: date | None = None) -> bool:
        day = today or self.today()
        return any(self._baseline(t, day) is not None for t in REACCEPT_TYPES)

    def pending_for(self, accepted: Iterable[tuple[str, str]], today: date | None = None) -> list[LegalDocument]:
        """Documents in effect that a user with these accepted pairs must (re-)accept. Pure."""
        day = today or self.today()
        have = set(accepted)
        docs = self.documents()
        pending: list[LegalDocument] = []
        for doc_type in REACCEPT_TYPES:
            baseline = self._baseline(doc_type, day)
            if baseline is None:
                continue
            satisfied = any(
                d.type == doc_type and (d.type, d.version) in have and d.effective_date >= baseline.effective_date
                for d in docs
            )
            current = self.current(doc_type, day)
            if not satisfied and current is not None:
                pending.append(current)
        return pending

    async def pending(self, user_id: object) -> list[LegalDocument]:
        """Documents the user must accept before using the Platform again (Req 22.7)."""
        day = self.today()
        if not self.reacceptance_in_force(day):
            return []
        uid = _uid(user_id)
        if uid is None:
            return []  # not a platform account (development subject)
        if self.store is None:
            raise RuntimeError("no legal acceptance store configured")
        return self.pending_for(await self.store.accepted(uid), day)

    async def needs_terms(self, user_id: str) -> bool:
        """``TermsSource`` of the Access_Gate. Store errors propagate (the Gate fails closed)."""
        return bool(await self.pending(user_id))

    # ---------------------------------------------------------------- acceptance

    async def accept(
        self, user_id: object, items: Iterable[tuple[str, str]], *, ip: str | None = None
    ) -> AcceptOutcome:
        """Record acceptance of the versions in effect (Req 5.4, 22.8). See the module docstring."""
        uid = _uid(user_id)
        if uid is None:
            raise ValueError("user_id is not a platform account id")
        if self.store is None:
            raise RuntimeError("no legal acceptance store configured")
        now = self.now()
        day = now.date()
        wanted = list(dict.fromkeys((str(t), str(v)) for t, v in items))
        if not wanted:
            raise LegalVersionNotCurrent("Choose the documents to accept.")
        for doc_type, version in wanted:
            current = self.current(doc_type, day) if doc_type in LEGAL_DOCUMENT_TYPES else None
            if current is None or current.version != version:
                raise LegalVersionNotCurrent()
        source_ip = _safe_ip(ip)

        def entry_for(doc_type: str, version: str) -> AuditEntry:
            return AuditEntry(
                action=ACTION_LEGAL_ACCEPTED,
                outcome="success",
                actor_id=str(uid),
                target_id=str(uid),
                source_ip=source_ip,
                details={"doc_type": doc_type, "version": version, "accepted_at": now.isoformat()},
                ts=now,
            )

        recorded = await self.store.record(uid, wanted, now=now, entry_for=entry_for)
        already = tuple(item for item in wanted if item not in set(recorded))
        pending = self.pending_for(await self.store.accepted(uid), day) if self.reacceptance_in_force(day) else []
        return AcceptOutcome(tuple(recorded), already, now, tuple(pending))

    # ---------------------------------------------------------------- cookie consent

    async def record_cookie_consent(
        self, user_id: object | None, choice: str, *, ip: str | None = None
    ) -> dict[str, Any]:
        """Audit one consent choice (Req 22.5, 22.6). Only where ``analytics.enabled``."""
        if not self.analytics_enabled:
            raise RuntimeError("analytics is disabled: there is no consent to record")
        if choice not in COOKIE_CHOICES:
            raise ValueError("choice must be accept or reject")
        if self.store is None:
            raise RuntimeError("no store configured for consent records")
        uid = _uid(user_id) if user_id is not None else None
        now = self.now()
        policy = self.current("cookies", now.date())
        details: dict[str, Any] = {"choice": choice, "cookie_policy_version": policy.version if policy else None}
        await self.store.audit(
            AuditEntry(
                action=ACTION_COOKIE_CONSENT,
                outcome="success",
                actor_id=str(uid) if uid is not None else None,
                target_id=str(uid) if uid is not None else None,
                source_ip=_safe_ip(ip),
                details=details,
                ts=now,
            )
        )
        return {**details, "recorded_at": now.isoformat()}


# ==================================================================== PII categories view


def _retention_hours(retention: Any, key: object) -> int | str | None:
    """Configured value of ``retention.<name>`` (hours, or a keyword such as ``after_model_built``)."""
    if retention is None or not isinstance(key, str) or not key.startswith("retention."):
        return None
    value = getattr(retention, key.split(".", 1)[1], None)
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int | str) else None


def privacy_categories(
    inventory: Mapping[str, Mapping[str, Any]] | None = None, retention: Any = None
) -> list[dict[str, Any]]:
    """Every PII category with label, purpose and retention (Req 21.6), in Glossary order.

    ``inventory`` defaults to ``docs/privacy/pii_inventory.yaml``
    (:func:`ddi_ai.privacy.export.load_inventory`); ``retention`` is the
    ``retention`` config section (``None``: no configured hours).
    """
    from ddi_ai.security.egress import PII_CATEGORIES, PII_CATEGORY_LABELS

    if inventory is None:
        from ddi_ai.privacy.export import load_inventory

        inventory = load_inventory()
    out: list[dict[str, Any]] = []
    for category in PII_CATEGORIES:
        entry = inventory.get(category) or {}
        key = entry.get("retention_key")
        out.append(
            {
                "id": category,
                "label": PII_CATEGORY_LABELS.get(category, category),
                "purpose": entry.get("purpose"),
                "retention": entry.get("retention"),
                "retention_key": key if isinstance(key, str) else None,
                "retention_hours": _retention_hours(retention, key),
            }
        )
    return out
