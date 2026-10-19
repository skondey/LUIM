"""Upload a built package to storage with signed URLs (task 26.2; Req 2.10).

Files go to ``<prefix>/<slug>/<version>/<path>`` on any :class:`FileStorage`
(default prefix ``published``, from ``publish.prefix``). Uploads are idempotent:
``.upload-index.json`` next to the files records the sha256 of every uploaded
path, and a file whose hash is unchanged (and still exists) is skipped.

Signed URLs (local backend): ``<base>/<key>?expires=<unix>&sig=<hex>`` where
``sig = HMAC-SHA256(DDI_SIGNING_KEY, "<key>\\n<expires>")``. :func:`SignedUrlSigner.verify`
checks signature (constant time) and expiry; a file server mounted at ``base``
calls it before serving. Without ``DDI_SIGNING_KEY`` the prod profile refuses to
sign; other profiles use a random per-process key (URLs die with the process).

The S3 backend in ``ddi_ai.storage.files`` is still a stub, so only local
storage is exercised; any FileStorage implementation works as the target.

The published ``course.json`` gets ``urls`` for learner and public files only;
instructor-only files are uploaded under ``instructor/`` and their signed URLs
go into the published ``instructor/index.json``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from ddi_ai.publisher.packager import (
    INSTRUCTOR_INDEX,
    MANIFEST_NAME,
    load_package,
    package_prefix,
    sha256_key,
)
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

UPLOAD_INDEX = ".upload-index.json"
DEFAULT_TTL_SECONDS = 7 * 24 * 3600
MIN_SIGNING_KEY_BYTES = 16


class UploadError(Exception):
    """The package could not be uploaded."""


class SignatureError(ValueError):
    """A signed URL is malformed, tampered with or expired."""


class SigningKeyMissingError(UploadError):
    """No signing key configured where one is required (prod)."""


class SignedUrlSigner:
    """HMAC-SHA256 signed URLs with expiry for locally served files."""

    def __init__(self, key: bytes, *, base: str = "/files", ttl_seconds: int = DEFAULT_TTL_SECONDS) -> None:
        if not isinstance(key, bytes) or len(key) < MIN_SIGNING_KEY_BYTES:
            raise ValueError(f"signing key must be at least {MIN_SIGNING_KEY_BYTES} bytes")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._key = key
        self.base = base.rstrip("/")
        self.ttl_seconds = ttl_seconds

    def _sig(self, key: str, expires: int) -> str:
        return hmac.new(self._key, f"{key}\n{expires}".encode("utf-8"), hashlib.sha256).hexdigest()

    def sign(self, key: str, *, ttl_seconds: int | None = None, now: float | None = None) -> str:
        now = time.time() if now is None else now
        expires = int(now) + int(ttl_seconds or self.ttl_seconds)
        return f"{self.base}/{quote(key, safe='/')}?expires={expires}&sig={self._sig(key, expires)}"

    def verify(self, url: str, *, now: float | None = None) -> str:
        """Return the storage key of a valid, unexpired URL; else raise :class:`SignatureError`."""
        try:
            parts = urlsplit(url)
        except ValueError as exc:
            raise SignatureError("malformed URL") from exc
        prefix = f"{self.base}/"
        if not parts.path.startswith(prefix):
            raise SignatureError("URL is outside the signed base path")
        key = unquote(parts.path[len(prefix):])
        query = parse_qs(parts.query, strict_parsing=False)
        exp_vals, sig_vals = query.get("expires", []), query.get("sig", [])
        if len(exp_vals) != 1 or len(sig_vals) != 1 or not exp_vals[0].isdigit():
            raise SignatureError("missing or duplicated expires/sig")
        expires = int(exp_vals[0])
        if not hmac.compare_digest(self._sig(key, expires), sig_vals[0]):
            raise SignatureError("bad signature")
        if (time.time() if now is None else now) >= expires:
            raise SignatureError("URL expired")
        if not key or ".." in key.split("/"):
            raise SignatureError("invalid key")
        return key


def signer_from_config(config: Any) -> SignedUrlSigner:
    """Signer from ``DDI_SIGNING_KEY`` + ``publish`` settings. Prod refuses without a key."""
    secret = config.secrets.ddi_signing_key
    raw = secret.get_secret_value().encode("utf-8") if secret is not None else b""
    publish = config.publish
    if not raw:
        if config.profile == "prod":
            raise SigningKeyMissingError("DDI_SIGNING_KEY is not set; refusing to sign URLs in prod")
        logger.warning("DDI_SIGNING_KEY not set: using a random per-process key (URLs expire with the process)")
        raw = os.urandom(32)
    elif len(raw) < MIN_SIGNING_KEY_BYTES:
        raise SigningKeyMissingError(f"DDI_SIGNING_KEY must be at least {MIN_SIGNING_KEY_BYTES} characters")
    return SignedUrlSigner(raw, base=publish.signed_url_base, ttl_seconds=publish.signed_url_ttl_seconds)


@dataclass
class UploadResult:
    slug: str
    version: str
    target_prefix: str  # <prefix>/<slug>/<version>
    uploaded: list[str] = field(default_factory=list)  # package-relative paths
    skipped: list[str] = field(default_factory=list)
    manifest: dict[str, Any] = field(default_factory=dict)  # published course.json
    manifest_url: str | None = None
    landing_url: str | None = None


class PackageUploader:
    """Copies a built package (``courses/<slug>/package``) to a target storage."""

    def __init__(
        self,
        source: FileStorage,
        target: FileStorage,
        signer: SignedUrlSigner,
        *,
        prefix: str = "published",
    ) -> None:
        self.source = source
        self.target = target
        self.signer = signer
        self.prefix = prefix.strip("/") or "published"

    def upload(self, slug: str) -> UploadResult:
        manifest, instructor_index = load_package(self.source, slug)
        version = str(manifest.get("version") or "")
        if not version or "/" in version or version in (".", ".."):
            raise UploadError(f"package manifest has an invalid version: {version!r}")
        pkg = package_prefix(slug)
        dest_root = f"{self.prefix}/{slug}/{version}"
        index_key = f"{dest_root}/{UPLOAD_INDEX}"
        try:
            index: dict[str, str] = json.loads(self.target.read_bytes(index_key).decode("utf-8"))
        except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
            index = {}
        result = UploadResult(slug, version, dest_root)

        entries = list(manifest.get("files") or []) + list(instructor_index.get("files") or [])
        for entry in entries:
            path = entry["path"]
            dest = f"{dest_root}/{path}"
            expected = entry["sha256"]
            if index.get(path) == expected and self.target.exists(dest):
                result.skipped.append(path)
                continue
            src = f"{pkg}/{path}"
            actual = sha256_key(self.source, src)
            if actual != expected:
                raise UploadError(f"{src}: sha256 mismatch with manifest (package changed; rebuild it)")
            with self.source.open(src) as fh:
                self.target.save(dest, fh)
            index[path] = expected
            result.uploaded.append(path)

        urls = {f["path"]: self.signer.sign(f"{dest_root}/{f['path']}") for f in manifest.get("files") or []}
        published_index = dict(instructor_index)
        published_index["urls"] = {
            f["path"]: self.signer.sign(f"{dest_root}/{f['path']}") for f in instructor_index.get("files") or []
        }
        manifest = dict(manifest)
        manifest["urls"] = urls
        manifest_key = f"{dest_root}/{MANIFEST_NAME}"
        manifest["manifest_url"] = self.signer.sign(manifest_key)
        manifest["landing_page_url"] = urls.get("landing.html")
        self.target.save(f"{dest_root}/{INSTRUCTOR_INDEX}", _dump(published_index))
        self.target.save(manifest_key, _dump(manifest))
        self.target.save(index_key, _dump(index))
        # Keep the source package manifest in sync with the published URLs.
        self.source.save(f"{pkg}/{MANIFEST_NAME}", _dump(manifest))
        result.manifest = manifest
        result.manifest_url = manifest["manifest_url"]
        result.landing_url = manifest["landing_page_url"]
        logger.info("uploaded %s %s: %d new, %d unchanged", slug, version, len(result.uploaded), len(result.skipped))
        return result


def _dump(obj: Mapping[str, Any] | dict[str, Any]) -> bytes:
    return (json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=False) + "\n").encode("utf-8")


__all__ = [
    "PackageUploader",
    "SignatureError",
    "SignedUrlSigner",
    "SigningKeyMissingError",
    "UploadError",
    "UploadResult",
    "signer_from_config",
]
