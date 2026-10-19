"""Course endpoints (task 28.1, Req 1.1).

* ``POST /api/courses/generate`` (admin/lecturer) - validates the request,
  records a ``queued`` run (owner = caller) in the checkpoint store, hands it to
  the :class:`~ddi_ai.api.launcher.RunLauncher` and returns 202 with the run id.
  ``mode``: ``plan`` (= ``plan-only``), ``auto`` or ``review``. ``cost_cap``
  may only lower ``budget.per_run_ceiling_usd``.
* ``GET /api/courses`` - courses planned so far (``courses/<slug>/spec/course.json``
  in file storage).
* ``GET /api/courses/{slug}`` - ``course.json`` plus an index of the stored
  assets under ``courses/<slug>/``.
* ``GET /api/courses/{slug}/status`` - whether the course exists and the
  caller's newest run for it.
* ``GET /api/courses/{slug}/files/{path}`` (task 29.2) - one stored asset
  (video, captions, quiz/widget JSON, ...). Strict path validation; answer
  keys / QA artefacts are admin-only. Local storage supports Range requests.

Slugs must match :data:`SLUG_PATTERN` (lower-case letters, digits, single
hyphens), so a slug can never contain ``/``, ``\\`` or ``..`` and storage keys
are always ``courses/<slug>/...``.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, Response

from ddi_ai.api.auth import AuthUser, require_role
from ddi_ai.api.deps import (
    VoiceRepos,
    get_config,
    get_current_user,
    get_repos,
    get_run_launcher,
    get_state_manager,
    get_storage,
)
from ddi_ai.api.launcher import RunLauncher, RunRequest
from ddi_ai.api.routers.runs import course_slug_of, run_summary, visible_runs
from ddi_ai.config.schema import AppConfig
from ddi_ai.models.base import utc_now
from ddi_ai.models.course import Course
from ddi_ai.models.run import GenerationRun, RunMode
from ddi_ai.orchestrator.agent import OrchestratorError, normalize_program_name
from ddi_ai.orchestrator.state_manager import StateManager, StateStoreError
from ddi_ai.storage.files import FileStorage, LocalFileStorage, StorageError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/courses", tags=["courses"])

HTTP_422 = 422
SLUG_PATTERN = r"^[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,119}$"
_SLUG = re.compile(SLUG_PATTERN)
COURSES_PREFIX = "courses"
MAX_ASSETS = 2000
MODE_ALIASES: dict[str, RunMode] = {"plan": "plan-only", "plan-only": "plan-only", "auto": "auto", "review": "review"}


def safe_slug(slug: str) -> str:
    """Reject anything that is not a plain course slug (no traversal into storage)."""
    if not isinstance(slug, str) or not _SLUG.fullmatch(slug):
        raise HTTPException(HTTP_422, "invalid course slug")
    return slug


def course_key(slug: str) -> str:
    return f"{COURSES_PREFIX}/{safe_slug(slug)}/spec/course.json"


# =============================================================== generate


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    program: str = Field(min_length=1, max_length=200)
    level: Literal["beginner", "intermediate", "advanced"] = "beginner"
    language: str = Field(default="en", pattern=r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$")
    hours: float | None = Field(default=None, gt=0, le=500)
    mode: Literal["plan", "plan-only", "auto", "review"] = "review"
    voice_profile_id: UUID | None = None
    cost_cap: float | None = Field(default=None, gt=0)


@router.post("/generate", status_code=status.HTTP_202_ACCEPTED)
async def generate_course(
    body: GenerateRequest,
    user: AuthUser = Depends(require_role("admin", "lecturer")),
    config: AppConfig = Depends(get_config),
    repos: VoiceRepos = Depends(get_repos),
    state_manager: StateManager = Depends(get_state_manager),
    launcher: RunLauncher = Depends(get_run_launcher),
) -> dict[str, Any]:
    try:
        program = normalize_program_name(body.program)
    except OrchestratorError as exc:
        raise HTTPException(HTTP_422, str(exc)) from exc
    mode = MODE_ALIASES[body.mode]
    if mode not in config.modes.allowed:
        raise HTTPException(HTTP_422, f"mode {mode!r} is not allowed; expected one of {config.modes.allowed}")
    ceiling = config.budget.per_run_ceiling_usd
    if body.cost_cap is not None and body.cost_cap > ceiling:
        raise HTTPException(HTTP_422, f"cost_cap exceeds the configured per-run ceiling ({ceiling:g} USD)")

    voice_profile_id: str | None = None
    if body.voice_profile_id is not None:
        profile = await repos.profiles.get(body.voice_profile_id)
        if profile is None or (profile.owner_id != user.id and not user.is_admin):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "voice profile not found")
        voice_profile_id = str(body.voice_profile_id)
    elif config.voice.default_profile_id:
        # Operator-configured default; VoiceHandler still enforces status + consent scope
        # (an unusable profile skips narration, it never falls back to the stock voice).
        voice_profile_id = config.voice.default_profile_id
        logger.info("using default voice profile %s", voice_profile_id)

    request = RunRequest(
        run_id=uuid4(), program=program, owner_id=user.id, level=body.level, language=body.language,
        mode=mode, voice_profile_id=voice_profile_id, hours=body.hours, cost_cap_usd=body.cost_cap,
    )
    now = utc_now()
    queued = GenerationRun(
        id=request.run_id, program_name=program, mode=mode, phase="understand", status="queued",
        params={
            **request.extra_params(), "level": body.level, "language": body.language,
            "voice_profile_id": voice_profile_id,
        },
        created_at=now, updated_at=now,
    )
    queued.log("run queued via API", requested_by=user.id)
    try:
        # Visible to GET /api/runs/{id} and the WebSocket before the worker starts.
        await run_in_threadpool(lambda: state_manager.save(queued, {}, completed=[], now=now))
    except StateStoreError as exc:
        logger.error("cannot queue run: %s", exc)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "run store unavailable") from exc
    launcher.launch(request)
    logger.info("run %s queued by %s (program=%r, mode=%s)", request.run_id, user.id, program, mode)
    rid = str(request.run_id)
    return {
        "run_id": rid,
        "status": "queued",
        "mode": mode,
        "status_url": f"/api/runs/{rid}",
        "events_url": f"/api/runs/{rid}/events",
    }


# ================================================================ reading


def _read_course(storage: FileStorage, slug: str) -> Course | None:
    key = course_key(slug)
    if not storage.exists(key):
        return None
    return Course.from_json(storage.read_bytes(key))


def _course_summary(course: Course) -> dict[str, Any]:
    return {
        "slug": course.slug,
        "title": course.title,
        "program_name": course.program_name,
        "level": course.level,
        "language": course.language,
        "status": course.status,
        "seasons": course.total_seasons,
        "updated_at": course.updated_at.isoformat(),
    }


def _list_courses(storage: FileStorage) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for key in storage.list(f"{COURSES_PREFIX}/"):
        parts = key.split("/")
        if len(parts) != 4 or parts[2:] != ["spec", "course.json"] or not _SLUG.fullmatch(parts[1]):
            continue
        try:
            course = Course.from_json(storage.read_bytes(key))
        except Exception:  # noqa: BLE001 - one broken file must not hide the others
            logger.warning("skipping unreadable %s", key)
            continue
        out.append(_course_summary(course))
    return sorted(out, key=lambda c: c["slug"])


@router.get("")
async def list_courses(
    user: AuthUser = Depends(get_current_user),
    storage: FileStorage = Depends(get_storage),
) -> list[dict[str, Any]]:
    try:
        return await run_in_threadpool(_list_courses, storage)
    except StorageError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "course storage unavailable") from exc


def _asset_index(storage: FileStorage, slug: str) -> list[dict[str, str]]:
    prefix = f"{COURSES_PREFIX}/{slug}/"
    keys = [k for k in storage.list(prefix) if k.startswith(prefix)][:MAX_ASSETS]
    return [{"key": k, "path": k[len(prefix):]} for k in keys]


@router.get("/{slug}")
async def get_course(
    slug: str,
    user: AuthUser = Depends(get_current_user),
    storage: FileStorage = Depends(get_storage),
) -> dict[str, Any]:
    slug = safe_slug(slug)
    try:
        course = await run_in_threadpool(_read_course, storage, slug)
        if course is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "course not found")
        assets = await run_in_threadpool(_asset_index, storage, slug)
    except StorageError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "course storage unavailable") from exc
    return {"course": course.to_dict(), "assets": assets, "assets_truncated": len(assets) >= MAX_ASSETS}


@router.get("/{slug}/status")
async def course_status(
    slug: str,
    user: AuthUser = Depends(get_current_user),
    storage: FileStorage = Depends(get_storage),
    state_manager: StateManager = Depends(get_state_manager),
) -> dict[str, Any]:
    slug = safe_slug(slug)
    try:
        course = await run_in_threadpool(_read_course, storage, slug)
    except StorageError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "course storage unavailable") from exc
    runs = [r for r in await visible_runs(state_manager, user) if course_slug_of(r) == slug]
    latest = runs[0] if runs else None
    return {
        "slug": slug,
        "course_exists": course is not None,
        "course_status": course.status if course is not None else None,
        "run": run_summary(latest) if latest is not None else None,
    }


# ================================================================== files (task 29.2)

_FILE_PATH = re.compile(r"^[A-Za-z0-9._/-]{1,512}$")
MEDIA_TYPES: dict[str, str] = {
    "mp4": "video/mp4",
    "vtt": "text/vtt; charset=utf-8",
    "png": "image/png",
    "json": "application/json",
    "md": "text/markdown; charset=utf-8",
    "wav": "audio/wav",
}
DEFAULT_MEDIA_TYPE = "application/octet-stream"


def safe_asset_path(path: str) -> str:
    """Validate a path relative to ``courses/<slug>/`` (charset, no traversal, no empty segments)."""
    if not isinstance(path, str) or not _FILE_PATH.fullmatch(path) or path.startswith("/"):
        raise HTTPException(HTTP_422, "invalid file path")
    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts) or ".." in path:
        raise HTTPException(HTTP_422, "invalid file path")
    return path


def is_restricted_asset(path: str) -> bool:
    """Answer keys and QA artefacts are admin-only."""
    lowered = path.lower()
    return "solution" in lowered or lowered.startswith("qa/") or lowered.startswith("assessments/solutions")


def media_type_for(path: str) -> str:
    ext = path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
    return MEDIA_TYPES.get(ext, DEFAULT_MEDIA_TYPE)


@router.get("/{slug}/files/{path:path}")
async def get_course_file(
    slug: str,
    path: str,
    user: AuthUser = Depends(get_current_user),
    storage: FileStorage = Depends(get_storage),
) -> Response:
    slug = safe_slug(slug)
    path = safe_asset_path(path)
    if is_restricted_asset(path) and not user.is_admin:
        # 404 rather than 403: do not confirm that an answer key exists.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
    key = f"{COURSES_PREFIX}/{slug}/{path}"
    media_type = media_type_for(path)
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=300"}
    if media_type == DEFAULT_MEDIA_TYPE:
        headers["Content-Disposition"] = "attachment"
    try:
        if not await run_in_threadpool(storage.exists, key):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
        if isinstance(storage, LocalFileStorage):
            # FileResponse handles HTTP Range requests (video seeking).
            local = storage._path_for(key)  # noqa: SLF001 - validated, root-confined path
            return FileResponse(local, media_type=media_type, headers=headers)
        data = await run_in_threadpool(storage.read_bytes, key)
    except StorageError as exc:
        raise HTTPException(HTTP_422, "invalid file path") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found") from exc
    return Response(content=data, media_type=media_type, headers=headers)
