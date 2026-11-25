"""Signed media endpoints (task 6.7; design: Access_Gate "Media"; Req 7.6, 7.7, 7.12).

* ``GET /api/media/sign?path=courses/<slug>/<asset>`` authorises the caller with
  :func:`luim.access.decide.decide` and returns ``{url, expires_at}``. The URL
  is ``/api/media/f/<path>?u=<uid>&exp=<unix>&sig=<hmac>`` and is valid for
  ``access.signed_url_ttl_minutes``. Without an active Entitlement for the course
  the answer is 402 with the Plan ref, so expired or revoked Entitlements get no
  new URLs (Req 7.12). Answer keys, QA artefacts and sandbox specs are Admin-only;
  other callers get the same 404 as for a missing file.
* ``GET /api/media/f/<path>?u=&exp=&sig=`` serves one file. The signature is the
  authorisation (``<video>``/``<track>`` cannot send a bearer token), so the route
  declares :data:`~luim.access.registry.PUBLIC` for the policy registry and
  checks the signature, path and expiry itself. Every failure gives the same 403
  with no content (Req 7.7). Local storage is served with ``FileResponse``, which
  handles ``Range``; other backends use :func:`parse_byte_range`.

Integration hooks (overridden by :func:`luim.api.main.create_app`):

* :func:`get_media_access` returns the caller's :class:`MediaAccess`. The
  default has no Subject, so ``decide()`` answers 401 (fail closed); the app
  builds it from the Access_Gate's ``Subject``.
* :func:`get_media_catalogue` answers Preview_Lesson and Plan-ref lookups. The
  default has no previews and no Plan refs; the app uses
  :class:`luim.api.catalogue.ConfigCatalogue`.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, BinaryIO, Protocol

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse

from luim.access.decide import FORBIDDEN, NOT_FOUND, decide
from luim.access.model import ADMIN, Decision, Deny, Policy, ResourceFacts, Scope, Subject
from luim.access.registry import PUBLIC, policy
from luim.access.signed_urls import (
    LINK_INVALID,
    MAX_PATH_CHARS,
    MediaPathError,
    MediaSigner,
    SignedUrlError,
    SigningKeyMissingError,
    signer_from_config,
    validate_media_path,
)
from luim.api.deps import get_config, get_storage
from luim.api.routers.courses import (
    COURSES_PREFIX,
    DEFAULT_MEDIA_TYPE,
    SLUG_PATTERN,
    is_restricted_asset,
    is_sandbox_spec,
    media_type_for,
)
from luim.config.schema import AppConfig
from luim.storage.files import FileStorage, LocalFileStorage, StorageError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/media", tags=["media"])

_SLUG = re.compile(SLUG_PATTERN)
STREAM_CHUNK_BYTES = 256 * 1024
INVALID_MEDIA_PATH = "invalid_media_path"


# ------------------------------------------------------------------ paths and scope


@dataclass(frozen=True)
class CourseAsset:
    """A storage key ``courses/<slug>/<asset>`` split into its parts."""

    key: str
    slug: str
    asset: str


def course_asset(path: str) -> CourseAsset:
    """Validate ``path`` and split it; raise :class:`MediaPathError` unless it is a course file."""
    key = validate_media_path(path)
    parts = key.split("/", 2)
    if len(parts) != 3 or parts[0] != COURSES_PREFIX or not _SLUG.fullmatch(parts[1]):
        raise MediaPathError("not a course file")
    return CourseAsset(key=key, slug=parts[1], asset=parts[2])


def course_scope(path: str) -> Scope:
    """Entitlement resolver: a course file needs an Entitlement for that course (Req 7.2, 7.3)."""
    return Scope.course(course_asset(path).slug)


def is_admin_only(asset: str) -> bool:
    """Answer keys, QA artefacts and sandbox specs (which embed answer keys) are Admin-only."""
    return is_restricted_asset(asset) or is_sandbox_spec(asset)


# Signed-in, verified, any role, Entitlement for the course (Authors are not
# bypassed here: this is learner viewing, not production, Req 7.9).
SIGN_POLICY = Policy(entitlement=course_scope)
# Used inside the sign route for Admin-only assets; not attached to a route.
ADMIN_ONLY_POLICY = Policy(roles=frozenset({ADMIN}), entitlement=course_scope)
# The signature authorises the file route; the registry still needs a declaration.
FILE_POLICY = PUBLIC


# ------------------------------------------------------------------ hooks


@dataclass(frozen=True)
class MediaAccess:
    """The caller as seen by the media routes. ``check`` runs the pure ``decide()``."""

    subject: Subject | None = None

    def check(self, access_policy: Policy, facts: ResourceFacts) -> Decision:
        return decide(self.subject, access_policy, facts)


async def get_media_access() -> MediaAccess:
    """Caller hook (override in task 7.17 with the gate's Subject). Default: anonymous, so 401."""
    return MediaAccess(subject=None)


class MediaCatalogue(Protocol):
    """Catalogue lookups the media routes need. Implementations may block (run in a thread)."""

    def is_preview(self, slug: str, asset: str) -> bool:
        """True if ``asset`` belongs to the course's Preview_Lesson (video or captions, Req 7.10)."""
        ...

    def plan_ref(self, slug: str) -> str | None:
        """Id of the Plan that would grant access to the course, for 402 bodies (Req 7.4)."""
        ...


class NoCatalogue:
    """Default catalogue: no Preview_Lessons, no Plan refs."""

    def is_preview(self, slug: str, asset: str) -> bool:
        return False

    def plan_ref(self, slug: str) -> str | None:
        return None


_NO_CATALOGUE = NoCatalogue()


def get_media_catalogue() -> MediaCatalogue:
    return _NO_CATALOGUE


def get_media_signer(config: AppConfig = Depends(get_config)) -> MediaSigner:
    try:
        return signer_from_config(config)
    except SigningKeyMissingError as exc:
        logger.error("media signing unavailable: %s", exc)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "media signing unavailable") from exc


# ------------------------------------------------------------------ responses

_NO_STORE = {"Cache-Control": "no-store"}


def _json_error(status_code: int, body: dict[str, object]) -> JSONResponse:
    headers = dict(_NO_STORE)
    if status_code == status.HTTP_401_UNAUTHORIZED:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(body, status_code=status_code, headers=headers)


def _error(status_code: int, code: str) -> JSONResponse:
    return _json_error(status_code, {"error": code})


def _deny(decision: Deny) -> JSONResponse:
    """Deny body only: an error code, plus the Plan ref for 402 (Req 7.4)."""
    return _json_error(decision.status, decision.body())


def _not_found() -> JSONResponse:
    return _error(status.HTTP_404_NOT_FOUND, NOT_FOUND)


def _link_invalid() -> JSONResponse:
    return _error(status.HTTP_403_FORBIDDEN, LINK_INVALID)


# ------------------------------------------------------------------ sign


@router.get("/sign")
@policy(SIGN_POLICY)
async def sign_media_url(
    path: Annotated[str, Query(min_length=1, max_length=MAX_PATH_CHARS)],
    access: MediaAccess = Depends(get_media_access),
    catalogue: MediaCatalogue = Depends(get_media_catalogue),
    signer: MediaSigner = Depends(get_media_signer),
    storage: FileStorage = Depends(get_storage),
) -> Response:
    try:
        target = course_asset(path)
    except MediaPathError:
        return _error(422, INVALID_MEDIA_PATH)

    admin_only = is_admin_only(target.asset)
    is_preview, plan_ref = await run_in_threadpool(
        lambda: (catalogue.is_preview(target.slug, target.asset), catalogue.plan_ref(target.slug))
    )
    facts = ResourceFacts(
        now=datetime.now(UTC),
        scope=Scope.course(target.slug),
        is_preview=bool(is_preview) and not admin_only,
        plan_ref=plan_ref,
    )
    decision = access.check(ADMIN_ONLY_POLICY if admin_only else SIGN_POLICY, facts)
    if isinstance(decision, Deny):
        if admin_only and decision.status == 403 and decision.code == FORBIDDEN:
            # Do not confirm that an answer key exists (same body as a missing file).
            return _not_found()
        return _deny(decision)

    subject = access.subject
    if subject is None or subject.user_id is None:  # unreachable for a non-public policy; fail closed
        return _error(status.HTTP_401_UNAUTHORIZED, "authentication_required")

    try:
        exists = await run_in_threadpool(storage.exists, target.key)
    except StorageError:
        exists = False
    if not exists:
        return _not_found()

    try:
        signed = signer.sign(target.key, subject.user_id)
    except ValueError:  # user id outside the signable charset
        logger.error("cannot sign media URL: user id is not signable")
        return _error(status.HTTP_403_FORBIDDEN, FORBIDDEN)
    return JSONResponse(
        {"url": signed.url, "expires_at": signed.expires_at.isoformat().replace("+00:00", "Z")},
        headers=dict(_NO_STORE),
    )


# ------------------------------------------------------------------ serve


class RangeNotSatisfiableError(ValueError):
    """The requested byte range lies outside the file."""


_RANGE = re.compile(r"bytes=(\d{0,19})-(\d{0,19})")


def parse_byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Parse one ``Range: bytes=`` spec into an inclusive ``(start, end)``.

    ``None`` means serve the whole file: no header, a syntactically invalid one,
    or a multi-range request (servers may ignore Range, RFC 9110 §14.2).
    Raises :class:`RangeNotSatisfiableError` for a valid range outside the file.
    """
    if not header:
        return None
    match = _RANGE.fullmatch(header.strip())
    if match is None:
        return None
    first, last = match.groups()
    if not first and not last:
        return None
    if not first:  # suffix range: the last N bytes
        length = int(last)
        if length == 0 or size == 0:
            raise RangeNotSatisfiableError(header)
        return max(size - length, 0), size - 1
    start = int(first)
    end = int(last) if last else size - 1
    if last and end < start:
        return None
    if start >= size:
        raise RangeNotSatisfiableError(header)
    return start, min(end, size - 1)


def _iter_file(fh: BinaryIO, start: int, length: int) -> Iterator[bytes]:
    try:
        fh.seek(start)
        remaining = length
        while remaining > 0:
            chunk = fh.read(min(STREAM_CHUNK_BYTES, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        fh.close()


def _file_headers(media_type: str) -> dict[str, str]:
    headers = {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",  # the URL carries the signature
        "Accept-Ranges": "bytes",
    }
    if media_type == DEFAULT_MEDIA_TYPE:
        headers["Content-Disposition"] = "attachment"
    return headers


def _open_sized(storage: FileStorage, key: str) -> tuple[BinaryIO, int]:
    fh = storage.open(key)
    try:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
    except BaseException:
        fh.close()
        raise
    return fh, size


async def _stream(storage: FileStorage, key: str, request: Request, media_type: str) -> Response:
    headers = _file_headers(media_type)
    fh, size = await run_in_threadpool(_open_sized, storage, key)
    try:
        byte_range = parse_byte_range(request.headers.get("range"), size)
    except RangeNotSatisfiableError:
        fh.close()
        return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
    if byte_range is None:
        start, end, code = 0, size - 1, status.HTTP_200_OK
    else:
        (start, end), code = byte_range, status.HTTP_206_PARTIAL_CONTENT
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    length = max(end - start + 1, 0)
    headers["Content-Length"] = str(length)
    return StreamingResponse(_iter_file(fh, start, length), status_code=code, media_type=media_type, headers=headers)


@router.get("/f/{path:path}")
@policy(FILE_POLICY)
async def get_media_file(
    request: Request,
    path: Annotated[str, Path(max_length=512)],
    u: Annotated[str, Query(max_length=512)] = "",
    exp: Annotated[str, Query(max_length=32)] = "",
    sig: Annotated[str, Query(max_length=256)] = "",
    signer: MediaSigner = Depends(get_media_signer),
    storage: FileStorage = Depends(get_storage),
) -> Response:
    try:
        signed = signer.verify(path, u, exp, sig)
        target = course_asset(signed.path)
    except SignedUrlError as exc:
        logger.info("media link refused: %s", exc.reason)
        return _link_invalid()
    except MediaPathError:
        return _link_invalid()

    media_type = media_type_for(target.asset)
    try:
        if not await run_in_threadpool(storage.exists, target.key):
            return _not_found()
        if isinstance(storage, LocalFileStorage):
            local = storage._path_for(target.key)  # noqa: SLF001 - validated, root-confined path
            # FileResponse answers Range requests (206/416) for video seeking.
            return FileResponse(local, media_type=media_type, headers=_file_headers(media_type))
        return await _stream(storage, target.key, request, media_type)
    except (StorageError, FileNotFoundError):
        return _not_found()


__all__ = [
    "ADMIN_ONLY_POLICY",
    "FILE_POLICY",
    "SIGN_POLICY",
    "CourseAsset",
    "MediaAccess",
    "MediaCatalogue",
    "NoCatalogue",
    "RangeNotSatisfiableError",
    "course_asset",
    "course_scope",
    "get_media_access",
    "get_media_catalogue",
    "get_media_signer",
    "is_admin_only",
    "parse_byte_range",
    "router",
]
