"""Storage-location registry: log sinks, file stores, caches and backups (Req 15.1, 15.2).

Pure data, the counterpart of :mod:`ddi_ai.security.egress` for places the
Platform writes PII outside database columns. Database columns are found by
``scripts/check_pii_inventory.py`` (task 25.3) from SQLAlchemy metadata
(``info={"pii": <category>}``); everything else is listed here. The checker
fails CI unless each category of each location lists that location's
:attr:`StorageLocation.id` under ``locations`` in
``docs/privacy/pii_inventory.yaml``.

``categories`` is what can end up in the location, after redaction: masked
emails (``a***@example.com``) are still email addresses. Adding a log sink,
file-store prefix or backup target that may hold PII means adding an entry.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ddi_ai.security.egress import (
    ASSISTANT_CONVERSATIONS,
    CONSENT_RECORDS,
    EMAIL_ADDRESSES,
    IP_ADDRESSES,
    NAMES,
    PII_CATEGORIES,
    PII_CATEGORY_LABELS,
    USER_BRAND_ASSETS,
    VOICE_EMBEDDINGS,
    VOICE_RECORDINGS,
)

LocationKind = Literal["log", "file_store", "cache", "backup"]
LOCATION_KINDS: tuple[LocationKind, ...] = ("log", "file_store", "cache", "backup")

ALL_CATEGORIES: frozenset[str] = frozenset(PII_CATEGORIES)


@dataclass(frozen=True, slots=True)
class StorageLocation:
    """One non-column place that stores PII.

    ``where`` is the concrete path, key prefix or sink (file-store keys are
    relative to ``storage.path``, ``/app/storage`` in production).
    """

    id: str
    kind: LocationKind
    where: str
    description: str
    categories: frozenset[str]
    note: str = ""


STORAGE_LOCATIONS: tuple[StorageLocation, ...] = (
    # ---------------------------------------------------------------- logs
    StorageLocation(
        id="log_api",
        kind="log",
        where="api container stdout -> Docker json-file driver (10 MB x 5)",
        description="FastAPI application loggers, gunicorn error log and error reports",
        categories=frozenset({EMAIL_ADDRESSES}),
        note="RedactingFilter masks emails to first character + domain and removes IPs (Req 15.7, 20.3).",
    ),
    StorageLocation(
        id="log_api_access",
        kind="log",
        where="gunicorn accesslog '-' (uvicorn.access) -> api container stdout -> json-file",
        description="HTTP access lines; client address comes from X-Forwarded-For (FORWARDED_ALLOW_IPS='*')",
        categories=frozenset({IP_ADDRESSES}),
        note="Req 15.7 keeps IPs out of application logs: the redactor must mask them on this logger.",
    ),
    StorageLocation(
        id="log_worker",
        kind="log",
        where="worker container stdout (celery --loglevel=INFO) -> json-file",
        description="Celery task logs: mail jobs, webhooks, privacy and retention jobs, generation runs",
        categories=frozenset({EMAIL_ADDRESSES}),
        note="Same RedactingFilter as the API (masked emails only).",
    ),
    StorageLocation(
        id="log_assistant",
        kind="log",
        where="Assistant logger -> api container stdout -> json-file",
        description="Assistant request and reply logs (Req 27.5)",
        categories=frozenset({ASSISTANT_CONVERSATIONS, EMAIL_ADDRESSES}),
        note="Message text is redacted before logging; masked emails can remain.",
    ),
    StorageLocation(
        id="log_caddy_access",
        kind="log",
        where="Caddyfile 'log { output stdout format json }' -> caddy container stdout -> json-file",
        description="Reverse-proxy access log with request.remote_ip / client_ip",
        categories=frozenset({IP_ADDRESSES}),
        note="Caddy redacts Cookie and Authorization headers by default; IPs are logged in full.",
    ),
    # ---------------------------------------------------------- file stores
    StorageLocation(
        id="store_voice_uploads",
        kind="file_store",
        where="voice/uploads/<upload_id>/",
        description="Raw voice uploads awaiting sample selection (ddi_ai.api.routers.voice_upload)",
        categories=frozenset({VOICE_RECORDINGS}),
    ),
    StorageLocation(
        id="store_voice_profiles",
        kind="file_store",
        where="voice/profiles/<profile_id>/ (enrollment/*.wav, verification/<challenge_id>.wav)",
        description="Enrollment samples and live-verification clips (purged on revoke)",
        categories=frozenset({VOICE_RECORDINGS}),
        note="Envelope-encrypted as *.enc after task 3.9 (Req 16.3).",
    ),
    StorageLocation(
        id="store_voice_consents",
        kind="file_store",
        where="voice/consents/<consent_id>/ (consent.json, signature.png)",
        description="Signed consent records with speaker name and signature image (FileConsentStore)",
        categories=frozenset({CONSENT_RECORDS, NAMES}),
    ),
    StorageLocation(
        id="store_xtts_latents",
        kind="file_store",
        where="voice.xtts.cache_dir (default data/voice/xtts_cache)",
        description="XTTS speaker latents and speaker_embedding, keyed by sample sha256",
        categories=frozenset({VOICE_EMBEDDINGS}),
    ),
    StorageLocation(
        id="store_brand_assets",
        kind="file_store",
        where="branding/assets/<uuid4>.<ext>",
        description=(
            "Re-encoded, metadata-free Brand_Asset images (ddi_ai.branding.assets); user rows "
            "go with the account, unreferenced files are removed by the hourly GC job"
        ),
        categories=frozenset({USER_BRAND_ASSETS}),
        note="Org Brand_Assets share the prefix and are not personal data; only user-owned files are PII.",
    ),
    StorageLocation(
        id="store_privacy_exports",
        kind="file_store",
        where="private/exports/<id>.zip.enc",
        description="Data-subject export ZIPs, one JSON per category (Req 21.1); deleted after 7 days",
        categories=ALL_CATEGORIES,
    ),
    # ---------------------------------------------------------------- cache
    StorageLocation(
        id="redis",
        kind="cache",
        where="redis service (AOF on the redis_data volume)",
        description="Rate-limit state keyed by IP (Req 15.4) and Celery broker messages for mail jobs",
        categories=frozenset({IP_ADDRESSES, EMAIL_ADDRESSES}),
        note="Rate-limit IP keys expire within retention.ratelimit_ip (default 24 h).",
    ),
    # -------------------------------------------------------------- backups
    StorageLocation(
        id="backup_staging",
        kind="backup",
        where="backup staging directory on the LUKS volume",
        description="pg_dump of Postgres and a copy of storage/ before upload",
        categories=ALL_CATEGORIES,
    ),
    StorageLocation(
        id="backup_restic",
        kind="backup",
        where="restic repository (off-host copy, repository-encrypted)",
        description="Encrypted off-host backups of the database and file storage",
        categories=ALL_CATEGORIES,
    ),
)


def locations_by_id() -> dict[str, StorageLocation]:
    return {loc.id: loc for loc in STORAGE_LOCATIONS}


def locations_by_category() -> dict[str, tuple[str, ...]]:
    """Category -> ids of the locations that may hold it (every Glossary category present)."""
    return {cat: tuple(loc.id for loc in STORAGE_LOCATIONS if cat in loc.categories) for cat in PII_CATEGORIES}


__all__ = [
    "ALL_CATEGORIES",
    "LOCATION_KINDS",
    "LocationKind",
    "PII_CATEGORIES",
    "PII_CATEGORY_LABELS",
    "STORAGE_LOCATIONS",
    "StorageLocation",
    "locations_by_category",
    "locations_by_id",
]
