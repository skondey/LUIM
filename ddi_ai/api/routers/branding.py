"""Branding API (luim task 4.1; design Part D; Req 21-24).

Routes
    ===============================================  ============  ==========================================
    ``GET /api/branding/public``                     PUBLIC        the 16 public fields, Org else Default (24.1)
    ``GET /api/branding/effective``                  signed in     the caller's Effective_Branding (24.2)
    ``PATCH /api/me/branding``                       signed in     ``{version, fields}`` -> ``{version, effective}``
    ``POST /api/me/branding/reset``                  signed in     ``{version}`` -> ``{version, effective}`` (21.5)
    ``POST /api/me/branding/assets/{role}``          signed in     multipart ``file``, ``version`` -> 201
    ``GET /api/admin/branding``                      Admin         stored Org_Branding, unset marked (24.3)
    ``PATCH /api/admin/branding``                    Admin         ``{version, fields}`` -> ``{version, org}``
    ``POST /api/admin/branding/reset``               Admin         ``{version}`` -> ``{version, org}`` (21.6)
    ``POST /api/admin/branding/assets/{role}``       Admin         multipart ``file``, ``version`` -> 201
    ``DELETE /api/admin/users/{user_id}/branding``   Admin         204 whether or not an override exists (24.6)
    ``GET /api/branding/assets/{asset_id}``          PUBLIC        Org assets to anyone, user assets to the owner
    ===============================================  ============  ==========================================

Access (decision b)
    Admin routes declare :data:`~ddi_ai.api.policies.ADMIN_ONLY`: the Access_Gate refuses
    every non-Admin with the same ``403 {"error": "forbidden"}`` (audited by the Gate's
    role-refusal path), whatever the target. No route takes another user's id for reading or
    changing an override; the only route naming a user is the Admin reset, which answers 204
    whether or not that user has an override (Req 24.10). The asset route is ``PUBLIC`` for
    the registry and checks the owner itself: a user Brand_Asset is served only to its owner;
    every other case, including a malformed or unknown id, gets the identical
    ``404 {"error": "not_found"}`` (Req 23.5, 23.11).

Limits
    State-changing routes are behind the existing CSRF middleware. Bodies are
    :class:`~ddi_ai.security.validation.StrictModel` with bounded values; the asset routes get
    a ``PlatformBodyLimits`` override of ``branding.asset_max_bytes + 1 MB``
    (:func:`ddi_ai.api.main.body_limits`) so a file just over the cap reaches the handler and
    gets ``422 asset_too_large`` while larger bodies keep the 413. Writes, resets and uploads
    are limited per IP and endpoint per 60 s at ``auth.endpoint_rate_limit_per_minute``
    through the shared auth limiter (``app.state.auth_rate_limiter``), checked before any
    other work: ``429 too_many_requests`` + ``Retry-After``.

Responses
    Every response that carries a version sends ``ETag: "v<version>"``. The public endpoint
    sends an ETag of its JSON and ``Cache-Control: no-cache`` (``If-None-Match`` gives 304);
    the others ``Cache-Control: no-store``. Assets: the stored ``Content-Type``,
    ``X-Content-Type-Options: nosniff``, and ``Cache-Control: public, max-age=31536000,
    immutable`` (Org) or ``private, max-age=3600`` (user) (Req 23.4).

Errors (design "Error Handling")
    ``422 invalid_input`` with ``fields`` and ``pairs``; ``422 asset_*`` naming the failed
    check; ``409 version_conflict`` + ``current_version``; ``503 not_recorded`` when the
    Audit_Log entry could not be written (nothing saved, Req 24.11); ``503
    branding_unavailable`` when ``app.state.branding_service`` is not wired (the test profile)
    or the store, storage or limiter fails.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Annotated, Any, Literal

from annotated_types import Ge, Le
from fastapi import APIRouter, Depends, File, Form, Path, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import Strict, field_validator
from starlette.concurrency import run_in_threadpool

from ddi_ai.access.decide import NOT_FOUND
from ddi_ai.access.gate import AccessDenied, Gate, GateUnavailable, TokenInvalid, get_gate, require
from ddi_ai.access.model import Subject
from ddi_ai.access.registry import PUBLIC, policy
from ddi_ai.api.policies import ADMIN_ONLY, SIGNED_IN
from ddi_ai.api.routers.auth import (
    AuthRateLimits,
    client_ip,
    get_auth_limits,
    get_auth_rate_limiter,
    safe_ip,
)
from ddi_ai.branding.assets import AssetRejected, AssetStorageError, aread_capped, parse_asset_id
from ddi_ai.branding.service import (
    BrandingService,
    BrandingServiceError,
    BrandingVersionConflict,
    version_conflict_body,
)
from ddi_ai.branding.validate import LEVEL_ORG, LEVEL_USER
from ddi_ai.security.errors import ApiError
from ddi_ai.security.ratelimit import RateLimiter, RateLimiterUnavailable
from ddi_ai.security.validation import StrictModel

logger = logging.getLogger(__name__)

router = APIRouter(tags=["branding"])

BRANDING_SERVICE_STATE_ATTR = "branding_service"

PUBLIC_PATH = "/api/branding/public"
EFFECTIVE_PATH = "/api/branding/effective"
ASSET_PATH = "/api/branding/assets/{asset_id}"
ME_PATH = "/api/me/branding"
ADMIN_PATH = "/api/admin/branding"
ADMIN_USER_RESET_PATH = "/api/admin/users/{user_id}/branding"
# Upload routes, matched in full by the PlatformBodyLimits override (ddi_ai.api.main.body_limits).
ASSET_UPLOAD_PATTERNS: tuple[str, ...] = (
    r"/api/me/branding/assets/[^/]+",
    r"/api/admin/branding/assets/[^/]+",
)

NO_STORE = {"Cache-Control": "no-store"}
PUBLIC_CACHE = "no-cache"
ORG_ASSET_CACHE = "public, max-age=31536000, immutable"
USER_ASSET_CACHE = "private, max-age=3600"
RATE_WINDOW_S = 60.0

UNAVAILABLE_CODE = "branding_unavailable"
UNAVAILABLE_MESSAGE = "Branding is temporarily unavailable. Try again shortly."
NOT_FOUND_BODY: Mapping[str, str] = {"error": NOT_FOUND}

MAX_VERSION = 2**62
MAX_SUBMITTED_FIELDS = 64  # more than the registry has; validate_submission names unknown ones
MAX_FIELD_NAME_CHARS = 64
_UUID_PATTERN = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"

AssetRole = Literal["logo", "brand_mark", "hero_art"]
# JSON integers only (no strings, no booleans), bounded for the OpenAPI check.
Version = Annotated[int, Strict(), Ge(0), Le(MAX_VERSION)]


# =================================================================== request models


class VersionBody(StrictModel):
    """``{version}``: the version the reset is based on (Req 24.7)."""

    version: Version


class BrandingPatch(StrictModel):
    """``{version, fields}``. ``fields`` is a partial map: absent = unchanged, ``null`` = unset.

    Names and values are checked by :func:`ddi_ai.branding.validate.validate_submission`,
    which reports every failing field (Req 22.2); here only the size is bounded.
    """

    version: Version
    fields: dict[str, Any]

    @field_validator("fields")
    @classmethod
    def _bounded(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > MAX_SUBMITTED_FIELDS:
            raise ValueError(f"at most {MAX_SUBMITTED_FIELDS} fields")
        if any(len(name) > MAX_FIELD_NAME_CHARS for name in value):
            raise ValueError(f"field names are at most {MAX_FIELD_NAME_CHARS} characters")
        return value


# =================================================================== dependencies and helpers


def branding_service_from_state(state: Any) -> BrandingService | None:
    service = getattr(state, BRANDING_SERVICE_STATE_ATTR, None)
    return service if isinstance(service, BrandingService) else None


def _unavailable_response() -> JSONResponse:
    return JSONResponse(
        {"error": UNAVAILABLE_CODE, "message": UNAVAILABLE_MESSAGE}, status_code=503, headers=dict(NO_STORE)
    )


def _unavailable_error() -> ApiError:
    return ApiError(503, UNAVAILABLE_CODE, UNAVAILABLE_MESSAGE, headers=NO_STORE)


def get_branding_service(request: Request) -> BrandingService:
    """``app.state.branding_service`` (SQL profiles; tests preset one), else 503."""
    service = branding_service_from_state(request.app.state)
    if service is None:
        logger.error("no branding service configured; refusing %s", request.url.path)
        raise _unavailable_error()
    return service


def ip_rate_limit(bucket: str) -> Callable[..., Awaitable[None]]:
    """Per-IP, per-endpoint limit at ``auth.endpoint_rate_limit_per_minute`` per 60 s (design Part D)."""

    async def branding_rate_limit(
        request: Request,
        limiter: RateLimiter = Depends(get_auth_rate_limiter),
        limits: AuthRateLimits = Depends(get_auth_limits),
    ) -> None:
        key = f"branding:{bucket}:ip:{client_ip(request) or 'unknown'}"
        try:
            retry = await run_in_threadpool(limiter.hit, key, limits.endpoint_per_minute, RATE_WINDOW_S)
        except RateLimiterUnavailable:
            logger.error("branding rate limiter unavailable; refusing request")
            raise _unavailable_error() from None
        if retry is None:
            return
        seconds = max(1, math.ceil(retry))
        raise ApiError(
            429,
            "too_many_requests",
            f"Too many requests. Try again in {seconds} second{'s' if seconds != 1 else ''}.",
            retry_after_s=seconds,
            headers={**NO_STORE, "Retry-After": str(seconds)},
        )

    branding_rate_limit.__name__ = f"branding_rate_limit_{bucket}"
    return branding_rate_limit


def etag_for_version(version: object) -> str:
    return f'"v{int(version)}"' if isinstance(version, int) and not isinstance(version, bool) else '"v0"'


def _versioned(body: Mapping[str, Any], status_code: int = 200) -> JSONResponse:
    """JSON with ``ETag: "v<version>"`` and ``Cache-Control: no-store``."""
    headers = {**NO_STORE, "ETag": etag_for_version(body.get("version"))}
    return JSONResponse(dict(body), status_code=status_code, headers=headers)


def failure_response(exc: BaseException, operation: str) -> JSONResponse:
    """The HTTP answer for a refused or failed branding operation. Nothing was saved."""
    if isinstance(exc, BrandingVersionConflict):
        return JSONResponse(version_conflict_body(exc), status_code=409, headers=dict(NO_STORE))
    if isinstance(exc, BrandingServiceError):  # 422 invalid_input, 503 not_recorded
        return JSONResponse(exc.body(), status_code=exc.status, headers=dict(NO_STORE))
    if isinstance(exc, AssetRejected):  # 422 naming the failed check (Req 23.2)
        return JSONResponse(exc.rejection.body(), status_code=exc.rejection.status, headers=dict(NO_STORE))
    if isinstance(exc, AssetStorageError):
        logger.error("branding %s failed: the Brand_Asset could not be stored", operation)
    else:
        logger.error("branding %s failed (%s)", operation, type(exc).__name__)
    return _unavailable_response()


async def _run(operation: str, call: Awaitable[Any]) -> Any | JSONResponse:
    """Await ``call``; any failure becomes its :func:`failure_response`."""
    try:
        return await call
    except Exception as exc:  # noqa: BLE001 - every failure answers without a stack trace
        return failure_response(exc, operation)


async def _read_upload(file: UploadFile, max_bytes: int) -> bytes:
    """At most ``max_bytes + 1`` bytes: enough for the service to answer ``asset_too_large``."""
    try:
        return await aread_capped(file, max_bytes)
    finally:
        await file.close()


# =================================================================== public and effective


def _public_etag(body: Mapping[str, Any]) -> str:
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return '"' + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32] + '"'


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    candidates = [item.strip() for item in header.split(",")]
    return "*" in candidates or etag in candidates or f"W/{etag}" in candidates


@router.get(PUBLIC_PATH)
@policy(PUBLIC)
async def public_branding(request: Request) -> Response:
    """The 16 public fields, Org_Branding else Default_Branding; never an override (Req 24.1)."""
    service = branding_service_from_state(request.app.state)
    if service is None:
        logger.error("no branding service configured; refusing %s", request.url.path)
        return _unavailable_response()
    result = await _run("public", service.public())
    if isinstance(result, JSONResponse):
        return result
    etag = _public_etag(result)
    headers = {"Cache-Control": PUBLIC_CACHE, "ETag": etag}
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return JSONResponse(result, headers=headers)


@router.get(EFFECTIVE_PATH)
async def effective_branding(
    subject: Subject = Depends(require(SIGNED_IN)),
    service: BrandingService = Depends(get_branding_service),
) -> Response:
    """The caller's Effective_Branding with sources, override, locks and version (Req 24.2)."""
    result = await _run("effective", service.effective(subject.user_id))
    return result if isinstance(result, JSONResponse) else _versioned(result)


# =================================================================== the caller's override


@router.patch(ME_PATH, dependencies=[Depends(ip_rate_limit("me_patch"))])
async def patch_my_branding(
    body: BrandingPatch,
    subject: Subject = Depends(require(SIGNED_IN)),
    service: BrandingService = Depends(get_branding_service),
) -> Response:
    """Save a partial User_Branding_Override (Req 21.4, 21.12, 22, 24.4, 24.7)."""
    result = await _run("save_override", service.save_override(subject.user_id, body.version, body.fields))
    return result if isinstance(result, JSONResponse) else _versioned(result)


@router.post(f"{ME_PATH}/reset", dependencies=[Depends(ip_rate_limit("me_reset"))])
async def reset_my_branding(
    body: VersionBody,
    subject: Subject = Depends(require(SIGNED_IN)),
    service: BrandingService = Depends(get_branding_service),
) -> Response:
    """Reset to organisation branding: every override field deleted (Req 21.5)."""
    result = await _run("reset_override", service.reset_override(subject.user_id, body.version))
    return result if isinstance(result, JSONResponse) else _versioned(result)


@router.post(f"{ME_PATH}/assets/{{role}}", status_code=201, dependencies=[Depends(ip_rate_limit("me_asset"))])
async def upload_my_asset(
    request: Request,
    role: AssetRole,
    file: Annotated[UploadFile, File()],
    version: Annotated[int, Form(ge=0, le=MAX_VERSION)],
    subject: Subject = Depends(require(SIGNED_IN)),
    service: BrandingService = Depends(get_branding_service),
) -> Response:
    """Upload the caller's Logo, Brand_Mark or Hero_Art; replaces that field's asset (Req 23.8)."""
    data = await _read_upload(file, service.max_bytes)
    result = await _run(
        "upload_override_asset",
        service.upload_asset(
            LEVEL_USER, role, data, version=version, actor_id=subject.user_id,
            source_ip=safe_ip(client_ip(request)),
        ),
    )
    return result if isinstance(result, JSONResponse) else _versioned(result, status_code=201)


# =================================================================== Org_Branding (Admins)


@router.get(ADMIN_PATH)
async def get_org_branding(
    subject: Subject = Depends(require(ADMIN_ONLY)),
    service: BrandingService = Depends(get_branding_service),
) -> Response:
    """Every Org_Branding field as stored, unset fields marked, and the version (Req 24.3)."""
    result = await _run("org_settings", service.org_settings())
    return result if isinstance(result, JSONResponse) else _versioned(result)


@router.patch(ADMIN_PATH, dependencies=[Depends(ip_rate_limit("org_patch"))])
async def patch_org_branding(
    request: Request,
    body: BrandingPatch,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    service: BrandingService = Depends(get_branding_service),
) -> Response:
    """Save a partial Org_Branding submission, ``locked_fields`` included; audited (Req 22, 24.5)."""
    result = await _run(
        "save_org",
        service.save_org(subject.user_id, body.version, body.fields, source_ip=safe_ip(client_ip(request))),
    )
    return result if isinstance(result, JSONResponse) else _versioned(result)


@router.post(f"{ADMIN_PATH}/reset", dependencies=[Depends(ip_rate_limit("org_reset"))])
async def reset_org_branding(
    request: Request,
    body: VersionBody,
    subject: Subject = Depends(require(ADMIN_ONLY)),
    service: BrandingService = Depends(get_branding_service),
) -> Response:
    """Reset to LUIM defaults: every Org field and lock cleared; overrides kept (Req 21.6)."""
    result = await _run(
        "reset_org", service.reset_org(subject.user_id, body.version, source_ip=safe_ip(client_ip(request)))
    )
    return result if isinstance(result, JSONResponse) else _versioned(result)


@router.post(f"{ADMIN_PATH}/assets/{{role}}", status_code=201, dependencies=[Depends(ip_rate_limit("org_asset"))])
async def upload_org_asset(
    request: Request,
    role: AssetRole,
    file: Annotated[UploadFile, File()],
    version: Annotated[int, Form(ge=0, le=MAX_VERSION)],
    subject: Subject = Depends(require(ADMIN_ONLY)),
    service: BrandingService = Depends(get_branding_service),
) -> Response:
    """Upload an Org Logo, Brand_Mark or Hero_Art; audited as ``branding.org.asset_uploaded``."""
    data = await _read_upload(file, service.max_bytes)
    result = await _run(
        "upload_org_asset",
        service.upload_asset(
            LEVEL_ORG, role, data, version=version, actor_id=subject.user_id,
            source_ip=safe_ip(client_ip(request)),
        ),
    )
    return result if isinstance(result, JSONResponse) else _versioned(result, status_code=201)


@router.delete(ADMIN_USER_RESET_PATH, status_code=204, dependencies=[Depends(ip_rate_limit("admin_user_reset"))])
async def admin_reset_user_branding(
    request: Request,
    user_id: Annotated[str, Path(min_length=36, max_length=36, pattern=_UUID_PATTERN)],
    subject: Subject = Depends(require(ADMIN_ONLY)),
    service: BrandingService = Depends(get_branding_service),
) -> Response:
    """Delete another user's override; 204 whether or not one exists, audited without values (Req 24.6, 24.10)."""
    result = await _run(
        "admin_reset_override",
        service.admin_reset_override(subject.user_id, user_id, source_ip=safe_ip(client_ip(request))),
    )
    if isinstance(result, JSONResponse):
        return result
    return Response(status_code=204, headers=dict(NO_STORE))


# =================================================================== serving Brand_Assets


def _not_found() -> JSONResponse:
    return JSONResponse(dict(NOT_FOUND_BODY), status_code=404, headers=dict(NO_STORE))


def _same_user(a: object, b: object) -> bool:
    try:
        return uuid.UUID(str(a)) == uuid.UUID(str(b))
    except (TypeError, ValueError):
        return False


async def _optional_subject(request: Request, gate: Gate | None) -> Subject | None:
    """The caller as the media routes resolve it: anonymous on a bad token, 503 if the Gate fails."""
    if gate is None:
        return None
    try:
        subject = await gate.subject_for(request)
    except TokenInvalid:
        return None
    except GateUnavailable:
        raise AccessDenied.unavailable() from None
    return subject if subject.authenticated else None


_SAFE_KEY = re.compile(r"^branding/assets/[0-9a-f-]{36}\.(png|jpg|jpeg|webp)$")


@router.get(ASSET_PATH)
@policy(PUBLIC)  # the handler checks the owner (design Part C "Serving")
async def get_brand_asset(
    request: Request,
    asset_id: Annotated[str, Path(min_length=1, max_length=64)],
    gate: Gate | None = Depends(get_gate),
) -> Response:
    """Org assets to anyone; user assets only to their owner; everything else the same 404."""
    subject = await _optional_subject(request, gate)
    service = branding_service_from_state(request.app.state)
    if service is None:
        logger.error("no branding service configured; refusing %s", request.url.path)
        return _unavailable_response()
    canonical = parse_asset_id(asset_id)
    if canonical is None:
        return _not_found()
    try:
        row = await service.store.asset(canonical)
    except Exception as exc:  # noqa: BLE001
        logger.error("brand asset lookup failed (%s)", type(exc).__name__)
        return _unavailable_response()
    if row is None:
        return _not_found()
    if row.owner_kind == "org":
        cache = ORG_ASSET_CACHE
    elif row.owner_kind == "user" and subject is not None and _same_user(row.owner_user_id, subject.user_id):
        cache = USER_ASSET_CACHE
    else:
        return _not_found()  # another user's asset or a signed-out visitor (Req 23.11)
    storage = service.storage
    if storage is None or not _SAFE_KEY.fullmatch(row.storage_key):
        logger.error("brand asset %s cannot be served: no storage or an unexpected key", canonical)
        return _not_found()
    try:
        data = await run_in_threadpool(storage.read_bytes, row.storage_key)
    except Exception as exc:  # noqa: BLE001 - a file removed by GC or storage outage: no content
        logger.warning("brand asset %s could not be read (%s)", canonical, type(exc).__name__)
        return _not_found()
    return Response(
        content=data,
        media_type=row.content_type,  # image/png, image/jpeg or image/webp (Req 23.4)
        headers={
            "Cache-Control": cache,
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
            "Cross-Origin-Resource-Policy": "same-origin",
        },
    )


__all__ = [
    "ASSET_UPLOAD_PATTERNS",
    "BRANDING_SERVICE_STATE_ATTR",
    "ORG_ASSET_CACHE",
    "USER_ASSET_CACHE",
    "BrandingPatch",
    "VersionBody",
    "branding_service_from_state",
    "etag_for_version",
    "failure_response",
    "get_branding_service",
    "ip_rate_limit",
    "router",
]
