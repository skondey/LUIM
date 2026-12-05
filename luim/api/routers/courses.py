"""Course endpoints (task 28.1, Req 1.1).

* ``POST /api/courses/generate`` (verified account) - validates the request,
  records a ``queued`` run (owner = caller) in the checkpoint store, hands it to
  the :class:`~luim.api.launcher.RunLauncher` and returns 202 with the run id.
  ``mode``: ``plan`` (= ``plan-only``), ``auto`` or ``review``. ``cost_cap``
  may only lower ``budget.per_run_ceiling_usd``.
* ``GET /api/courses`` - courses planned so far (``courses/<slug>/spec/course.json``
  in file storage).
* ``GET /api/courses/{slug}`` - ``course.json`` plus an index of the stored
  assets under ``courses/<slug>/``, and the Current_Run fields
  (``current_run_sandbox_labs``, ``current_run_certification``, ``exam_settings``; Req 8.1, 8.2, 8.5).
* ``GET /api/courses/{slug}/status`` - whether the course exists and the
  caller's newest run for it.
* ``GET /api/courses/{slug}/meta`` / ``PATCH /api/courses/{slug}`` (admin/lecturer)
  - editable metadata: ``title``/``level``/``language`` are written into
  ``course.json`` in place (other keys untouched, result re-validated);
  ``subtitle``/``description`` go to ``spec/course_meta.json`` because the
  strict ``Course`` schema has no field for them.
  Every successful PATCH writes ``course.edited`` (field names, no values) to the Audit_Log.
* Course edits after creation (spec author-voice-and-video-quality-fix, C8; helpers in
  :mod:`luim.api.course_edits`). Owner (``run.params["owner_id"]`` of the course's runs)
  or Admin only; anyone else gets 403 and nothing changes:

  - ``GET /api/courses/{slug}/voice`` - the current narrator and whether the caller may edit.
  - ``POST /api/courses/{slug}/voice`` ``{voice_profile_id | voice_name, voice_version?}`` -
    checks the profile (active, the caller's, consent in force for this course and narration,
    not the offline ``fake`` provider outside the test profile) and answers an estimate
    (characters, ElevenLabs credits, USD only when priced); nothing is queued. Sending the
    same body with ``confirm: true`` and ``estimate_id`` queues a run that continues from
    EXECUTE with that voice (202). Never a stock-voice fallback.
  - ``POST /api/courses/{slug}/lessons`` ``{section_id | new_section, title, summary, type, ...}``
    - appends the lesson(s) to ``course.json`` and starts a run limited to the new lesson ids (202).
  - ``POST /api/courses/{slug}/lessons/{lesson_id}/content`` ``{instructions}`` - extends one
    lesson; the previous script is kept in ``script_revisions/`` and only that lesson is
    rewritten, re-narrated and re-rendered (202).

  Audit_Log actions: ``course.voice_changed`` (on confirm) and ``course.content_added``.
* Generate also accepts program options (audience, goals, prerequisites,
  focus/exclude topics, include_quizzes/labs, demo_emphasis, visual_style);
  they are stored in ``run.params`` (:data:`PROGRAM_OPTION_KEYS`) for the agents.
* Course options, also stored in ``run.params``: ``children_animation`` (style
  recorded only), ``voice`` (:class:`VoiceChoice`: ``luim`` / ``profile`` /
  ``provider``), ``certification`` (practice exam stage) and ``labs`` (false skips
  the sandbox and demo stages for that run).
* ``GET /api/courses/{slug}/files/{path}`` (task 29.2) - one stored asset
  (video, captions, quiz/widget JSON, ...). Strict path validation; answer
  keys / QA artefacts are admin-only. Stored files are no longer served here
  (Req 7.6): the route answers ``307`` to a short-lived signed
  ``/api/media/f/...`` URL (:mod:`luim.api.routers.media`). Only the learner
  views of a sandbox spec, of a quiz file and of ``spec/course.json`` are derived
  data with the answer fields removed, so they are returned directly (Req 13.3).
* Lessons marked ``quality_failed`` (``spec/lesson_status.json``, paid-access
  task 18.15, Req 32.6) are listed as unavailable in ``GET /api/courses/{slug}``
  (``lesson_availability``), and their files answer 409 to Learners; the
  course's other lessons are unaffected.

Access (paid-access task 7.17; Req 7.2, 7.8, 7.9): every route declares a
Policy. Customized-course creation uses the verified-account policy; listing,
status, metadata and editing remain :data:`~luim.api.policies.STUDIO` (Authors
and Admins). The course document and its files are :data:`COURSE_CONTENT`: an
Entitlement for the course (Plan ref from the catalogue for 402), with the
Author/Admin role bypass.

Slugs must match :data:`SLUG_PATTERN` (lower-case letters, digits, single
hyphens), so a slug can never contain ``/``, ``\\`` or ``..`` and storage keys
are always ``courses/<slug>/...``.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, status
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection, Request
from starlette.responses import RedirectResponse, Response

from luim.access.gate import RequiredScope
from luim.access.model import Policy, Scope
from luim.access.signed_urls import SigningKeyMissingError, signer_from_config
from luim.api import course_edits as ce
from luim.api.auth import AuthUser
from luim.api.deps import (
    VoiceRepos,
    get_config,
    get_repos,
    get_run_launcher,
    get_state_manager,
    get_storage,
    require_user,
)
from luim.api.launcher import RunLauncher, RunRequest
from luim.api.policies import COURSE_CREATION, STUDIO
from luim.api.routers.runs import course_slug_of, run_summary, visible_runs
from luim.api.routers.voice_verification import PROVIDER_VOICE_ID_PATTERN
from luim.assessment.learner_view import strip_answer_fields
from luim.config.schema import AppConfig
from luim.models.base import utc_now
from luim.models.course import (
    MAX_LESSON_MINUTES,
    MAX_LESSONS_PER_SEASON,
    MAX_TOTAL_SEASONS,
    MIN_LESSON_MINUTES,
    Course,
    LessonType,
)
from luim.models.run import GenerationRun, RunMode
from luim.orchestrator.agent import OrchestratorError, normalize_program_name
from luim.orchestrator.stages import certification_enabled, lab_option_enabled, labs_enabled
from luim.orchestrator.state_manager import StateManager, StateStoreError
from luim.publisher.packager import QUALITY_FAILED, QUALITY_FAILED_MESSAGE, lesson_id_of, read_lesson_status
from luim.storage.files import FileStorage, StorageError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/courses", tags=["courses"])

HTTP_422 = 422
SLUG_PATTERN = r"^[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,119}$"
_SLUG = re.compile(SLUG_PATTERN)
COURSES_PREFIX = "courses"
MAX_ASSETS = 2000
MODE_ALIASES: dict[str, RunMode] = {"plan": "plan-only", "plan-only": "plan-only", "auto": "auto", "review": "review"}

# Catalogue lookups (Plan ref, Preview_Lesson) live on ``app.state.catalogue`` (create_app).
CATALOGUE_STATE_ATTR = "catalogue"


def course_requirement(conn: HTTPConnection) -> RequiredScope | None:
    """Entitlement resolver for ``{slug}`` routes: the course scope, its Plan ref and preview flag.

    An invalid slug resolves to ``None``, so the Gate refuses Learners (fail
    closed) before the route answers 422 to Authors and Admins.
    """
    slug = conn.path_params.get("slug")
    if not isinstance(slug, str) or not _SLUG.fullmatch(slug):
        return None
    catalogue = getattr(conn.app.state, CATALOGUE_STATE_ATTR, None)
    plan_ref = catalogue.plan_ref(slug) if catalogue is not None else None
    path = conn.path_params.get("path")
    is_preview = bool(
        catalogue is not None
        and isinstance(path, str)
        and not is_restricted_asset(path)
        and not is_sandbox_spec(path)
        and catalogue.is_preview(slug, path)
    )
    return RequiredScope(Scope.course(slug), plan_ref=plan_ref, is_preview=is_preview)


# The course document and its files: Entitlement for the course (Req 7.2); Authors and
# Admins reach them by role, because the studio's course pages use them (Req 7.9).
COURSE_CONTENT = Policy(entitlement=course_requirement, production=True)


def safe_slug(slug: str) -> str:
    """Reject anything that is not a plain course slug (no traversal into storage)."""
    if not isinstance(slug, str) or not _SLUG.fullmatch(slug):
        raise HTTPException(HTTP_422, "invalid course slug")
    return slug


def course_key(slug: str) -> str:
    return f"{COURSES_PREFIX}/{safe_slug(slug)}/spec/course.json"


# =============================================================== generate


MAX_GOALS = 10
MAX_TOPICS = 20
GoalText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
TopicText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
DemoEmphasis = Literal["balanced", "demo_heavy"]
VisualStyle = Literal["brand_gradient", "photo", "solid"]

# Program options stored verbatim in ``run.params`` (JSON-safe) for the downstream agents.
PROGRAM_OPTION_KEYS: tuple[str, ...] = (
    "audience", "goals", "prerequisites", "focus_topics", "exclude_topics",
    "include_quizzes", "include_labs", "demo_emphasis", "visual_style",
)


def _dedupe(items: list[str]) -> list[str]:
    """Drop case-insensitive duplicates, keeping the first spelling and the order."""
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


VoiceMode = Literal["luim", "profile", "provider"]


class VoiceChoice(BaseModel):
    """Narrator of the course.

    ``luim`` (default): Luim's default voice, as before. ``profile``: one of the caller's voice
    profiles (``profile_id``). ``provider``: an ElevenLabs voice (``provider_voice_id``) that the
    caller owns, i.e. linked to one of their voice profiles.
    """

    model_config = ConfigDict(extra="forbid")

    mode: VoiceMode = "luim"
    profile_id: str | None = Field(default=None, max_length=64)
    provider: Literal["elevenlabs"] | None = None
    provider_voice_id: str | None = Field(default=None, pattern=PROVIDER_VOICE_ID_PATTERN, max_length=128)

    @model_validator(mode="after")
    def _fields_match_mode(self) -> VoiceChoice:
        given = [
            name for name, value in (
                ("profile_id", self.profile_id), ("provider", self.provider),
                ("provider_voice_id", self.provider_voice_id),
            ) if value is not None
        ]  # fmt: skip
        if self.mode == "luim":
            if given:
                raise ValueError(f"voice mode 'luim' takes no {', '.join(given)}")
        elif self.mode == "profile":
            if self.profile_id is None or given != ["profile_id"]:
                raise ValueError("voice mode 'profile' takes only profile_id")
            try:
                self.profile_id = str(UUID(self.profile_id))
            except ValueError as exc:
                raise ValueError("voice.profile_id must be a voice profile id") from exc
        elif self.provider is None or self.provider_voice_id is None or given != ["provider", "provider_voice_id"]:
            raise ValueError("voice mode 'provider' takes provider and provider_voice_id only")
        return self


class CertificationOptions(BaseModel):
    """Certification prep: when enabled, the run adds a question bank and a practice exam."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    exam_name: str | None = Field(default=None, max_length=200)

    @field_validator("exam_name")
    @classmethod
    def _blank_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


class LabOptions(BaseModel):
    """Lab sub-options, used only while the Labs_Flag (``labs``) is on (Requirement 11)."""

    model_config = ConfigDict(extra="forbid")

    sandboxes: bool = True  # sandbox labs stage
    demos: bool = True  # demo recordings stage


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    program: str = Field(min_length=1, max_length=200)
    level: Literal["beginner", "intermediate", "advanced"] = "beginner"
    language: str = Field(default="en", pattern=r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$", max_length=35)
    hours: float | None = Field(default=None, gt=0, le=500)
    mode: Literal["plan", "plan-only", "auto", "review"] = "review"
    voice_profile_id: Annotated[UUID, Field(json_schema_extra={"maxLength": 36})] | None = None
    cost_cap: float | None = Field(default=None, gt=0, le=100000)
    # -- program options (all optional; read by the researcher/architect from run.params)
    audience: str | None = Field(default=None, max_length=200)
    goals: list[GoalText] = Field(default_factory=list, max_length=MAX_GOALS)
    prerequisites: str | None = Field(default=None, max_length=500)
    focus_topics: list[TopicText] = Field(default_factory=list, max_length=MAX_TOPICS)
    exclude_topics: list[TopicText] = Field(default_factory=list, max_length=MAX_TOPICS)
    include_quizzes: bool = True
    include_labs: bool = True
    demo_emphasis: DemoEmphasis = "demo_heavy"
    visual_style: VisualStyle = "brand_gradient"
    # -- course options (run params, see RUN_OPTION_KEYS)
    children_animation: bool = False  # animated style for children's courses (style recorded only, see stages)
    voice: VoiceChoice = Field(default_factory=VoiceChoice)
    certification: CertificationOptions = Field(default_factory=CertificationOptions)
    labs: bool = True  # false: no sandbox labs or demo recordings for this run
    lab_options: LabOptions = Field(default_factory=LabOptions)  # sub-options, used while labs is on

    @field_validator("audience", "prerequisites")
    @classmethod
    def _blank_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("goals", "focus_topics", "exclude_topics")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        return _dedupe(value)

    @model_validator(mode="after")
    def _no_topic_conflict(self) -> GenerateRequest:
        both = {t.casefold() for t in self.focus_topics} & {t.casefold() for t in self.exclude_topics}
        if both:
            raise ValueError(f"topics cannot be both focused and excluded: {sorted(both)}")
        return self

    @model_validator(mode="after")
    def _labs_from_alias(self) -> GenerateRequest:
        # Deprecated alias: include_labs sets labs only when labs was not sent. labs wins when both are sent.
        if "labs" not in self.model_fields_set and "include_labs" in self.model_fields_set:
            self.labs = self.include_labs
        return self

    def program_options(self) -> dict[str, Any]:
        """JSON-safe options for ``run.params`` (program options and course options).

        ``include_labs`` is stored as the request sent it; ``labs`` and ``lab_options`` hold the resolved values.
        """
        options: dict[str, Any] = {key: getattr(self, key) for key in PROGRAM_OPTION_KEYS}
        options.update(
            children_animation=self.children_animation,
            voice=self.voice.model_dump(mode="json"),
            certification=self.certification.model_dump(mode="json"),
            labs=self.labs,
            lab_options=self.lab_options.model_dump(mode="json"),
        )
        return options


@dataclass(frozen=True)
class ProgramRunRequest(RunRequest):
    """:class:`RunRequest` that also records the program options in ``run.params``."""

    options: Mapping[str, Any] = field(default_factory=dict)

    def extra_params(self) -> dict[str, Any]:
        # Options never override the launcher's own keys (owner_id, hours, cost cap).
        return {**dict(self.options), **super().extra_params()}


async def _narrator_profile_id(
    body: GenerateRequest, user: AuthUser, repos: VoiceRepos, config: AppConfig
) -> str | None:
    """The voice profile that narrates the run; None leaves the configured stock voice to the handler.

    * ``luim`` (default): ``voice_profile_id`` when sent, else ``voice.default_profile_id``.
    * ``profile``: ``voice.profile_id``, checked like ``voice_profile_id`` (the caller's, or Admin).
    * ``provider``: the caller's own profile linked to ``voice.provider_voice_id``. A voice the
      caller does not own is refused (403); a profile that is not active is refused (422).
      Consent is still checked when narration starts (VoiceHandler), never bypassed here.
    """
    voice = body.voice
    if voice.mode != "luim" and body.voice_profile_id is not None:
        raise HTTPException(HTTP_422, "send voice_profile_id only with voice mode 'luim'")
    if voice.mode == "provider":
        return await _owned_provider_profile(voice, user, repos)
    requested = UUID(voice.profile_id) if voice.mode == "profile" else body.voice_profile_id
    if requested is not None:
        profile = await repos.profiles.get(requested)
        if profile is None or (profile.owner_id != user.id and not user.is_admin):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "voice profile not found")
        return str(requested)
    if config.voice.default_profile_id:
        # Operator-configured default; VoiceHandler still enforces status + consent scope
        # (an unusable profile skips narration, it never falls back to the stock voice).
        logger.info("using default voice profile %s", config.voice.default_profile_id)
        return config.voice.default_profile_id
    return None


async def _owned_provider_profile(voice: VoiceChoice, user: AuthUser, repos: VoiceRepos) -> str:
    """The caller's active voice profile for an ElevenLabs voice (``mode: provider``)."""
    mine = [
        p for p in await repos.profiles.list_by_owner(user.id)
        if p.provider == voice.provider and p.provider_voice_id == voice.provider_voice_id
    ]  # fmt: skip
    if not mine:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "this ElevenLabs voice is not one of your voice profiles; link it to a profile first "
            "(POST /api/voice/profiles/{profile_id}/link-provider-voice), or use mode 'profile'",
        )
    active = [p for p in mine if p.status == "active"]
    if not active:
        raise HTTPException(HTTP_422, f"your voice profile for this voice is {mine[0].status}, not active")
    return str(active[0].id)


@router.post("/generate", status_code=status.HTTP_202_ACCEPTED)
async def generate_course(
    body: GenerateRequest,
    user: AuthUser = Depends(require_user(COURSE_CREATION)),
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

    voice_profile_id = await _narrator_profile_id(body, user, repos, config)

    request = ProgramRunRequest(
        run_id=uuid4(), program=program, owner_id=user.id, level=body.level, language=body.language,
        mode=mode, voice_profile_id=voice_profile_id, hours=body.hours, cost_cap_usd=body.cost_cap,
        options=body.program_options(),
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
    user: AuthUser = Depends(require_user(STUDIO)),
    storage: FileStorage = Depends(get_storage),
) -> list[dict[str, Any]]:
    try:
        return await run_in_threadpool(_list_courses, storage)
    except StorageError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "course storage unavailable") from exc


def _asset_index(storage: FileStorage, slug: str, *, admin: bool) -> list[dict[str, str]]:
    prefix = f"{COURSES_PREFIX}/{slug}/"
    keys = [k for k in storage.list(prefix) if k.startswith(prefix)]
    # Non-admins get no listing of restricted files: the file route answers 404 for them too.
    visible = [k for k in keys if admin or not is_restricted_asset(k[len(prefix):])][:MAX_ASSETS]
    return [{"key": k, "path": k[len(prefix):]} for k in visible]


def current_run_fields(run: GenerationRun | None, config: AppConfig) -> dict[str, Any]:
    """Current_Run fields of ``GET /api/courses/{slug}`` (Req 7.3, 8.1, 8.2, 8.5).

    ``current_run_sandbox_labs`` is true only when the Labs_Flag and ``lab_options.sandboxes`` are both
    on. ``exam_settings`` comes from ``config.execute.practice_exam`` and is set only while
    certification is on for the run. Without a Current_Run every field is null, so the outline hides
    the Sandbox_Lab_Note and the Practice_Exam_Card.
    """
    if run is None:
        return {"current_run_sandbox_labs": None, "current_run_certification": None, "exam_settings": None}
    params = run.params
    certify = certification_enabled(params)
    exam = config.execute.practice_exam
    exam_settings = (
        {
            "question_count": exam.question_count,
            "pass_mark": exam.pass_mark,
        }
        if certify
        else None
    )
    return {
        "current_run_sandbox_labs": labs_enabled(params) and lab_option_enabled(params, "sandboxes"),
        "current_run_certification": certify,
        "exam_settings": exam_settings,
    }


def course_current_run(state_manager: StateManager, slug: str) -> GenerationRun | None:
    """The Current_Run of ``slug``: its newest run whose status is ``completed``, whatever the owner.

    A run that is queued, running, paused, failed or cancelled does not count. The newest run is
    the one with the latest ``created_at``, the order :func:`~luim.api.routers.runs.visible_runs`
    uses. Every checkpoint in the run store is read, because the Author who created the run is
    usually not the caller. Callers must not return run data to a Learner: only the fields built
    by :func:`current_run_fields` leave the server. If no completed run exists, this returns None.

    Blocking: call it through ``run_in_threadpool``. Raises :class:`StateStoreError` when the store fails.
    """
    newest: GenerationRun | None = None
    for run_id in state_manager.list_run_ids():
        loaded = state_manager.load(run_id)
        if loaded is None:
            continue
        run = loaded[0]
        if run.status != "completed" or course_slug_of(run) != slug:
            continue
        if newest is None or run.created_at > newest.created_at:
            newest = run
    return newest


@router.get("/{slug}")
async def get_course(
    slug: Annotated[str, Path(max_length=255)],
    user: AuthUser = Depends(require_user(COURSE_CONTENT)),
    storage: FileStorage = Depends(get_storage),
    state_manager: StateManager = Depends(get_state_manager),
    config: AppConfig = Depends(get_config),
) -> dict[str, Any]:
    """Course document, asset index, lesson availability and the Current_Run fields.

    The Current_Run is the newest completed run of the course (:func:`course_current_run`). It is
    looked up for every caller, not only the caller's own runs. Without one, the three Current_Run
    fields are null (Req 8.5).
    """
    slug = safe_slug(slug)
    try:
        course = await run_in_threadpool(_read_course, storage, slug)
        if course is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "course not found")
        assets = await run_in_threadpool(_asset_index, storage, slug, admin=user.is_admin)
        failed = await run_in_threadpool(read_lesson_status, storage, slug)
    except StorageError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "course storage unavailable") from exc
    try:
        current = await run_in_threadpool(course_current_run, state_manager, slug)
    except StateStoreError as exc:
        logger.error("run store unavailable: %s", exc)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "run store unavailable") from exc
    document = course.to_dict()
    if not user.is_admin:
        # Only the quiz questions of each season lose their answer fields; rubrics stay (Req 13.3).
        document = strip_course_quiz_answers(document)
    return {
        "course": document,
        "assets": assets,
        "assets_truncated": len(assets) >= MAX_ASSETS,
        "lesson_availability": lesson_availability(course, failed),
        **current_run_fields(current, config),
    }


def lesson_availability(course: Course, failed: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per lesson: available, or failed quality checks and unavailable for playback (Req 32.6)."""
    out: dict[str, dict[str, Any]] = {}
    for lesson in course.lessons:
        if lesson.id in failed:
            out[lesson.id] = {"available": False, "status": QUALITY_FAILED, "message": QUALITY_FAILED_MESSAGE}
        else:
            out[lesson.id] = {"available": True, "status": "available"}
    return out


@router.get("/{slug}/status")
async def course_status(
    slug: Annotated[str, Path(max_length=255)],
    user: AuthUser = Depends(require_user(STUDIO)),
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


# ================================================================ edit metadata

LanguageCode = Annotated[str, StringConstraints(pattern=r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$", max_length=16)]
MAX_TITLE = 500
MAX_SUBTITLE = 300
MAX_DESCRIPTION = 5000


def meta_key(slug: str) -> str:
    """Sidecar for display metadata that ``course.json`` (strict schema) has no field for."""
    return f"{COURSES_PREFIX}/{safe_slug(slug)}/spec/course_meta.json"


class CourseUpdateRequest(BaseModel):
    """``PATCH /api/courses/{slug}``: only the fields sent are changed.

    ``title``/``level``/``language`` live in ``course.json``; ``subtitle`` and
    ``description`` in ``spec/course_meta.json`` (``null`` or ``""`` clears them).
    """

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=MAX_TITLE)
    subtitle: str | None = Field(default=None, max_length=MAX_SUBTITLE)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION)
    level: Literal["beginner", "intermediate", "advanced"] | None = None
    language: LanguageCode | None = None

    @field_validator("title", "subtitle", "description")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _required_fields(self) -> CourseUpdateRequest:
        sent = self.model_fields_set
        if not sent:
            raise ValueError("send at least one field to update")
        if "title" in sent and not self.title:
            raise ValueError("title must not be empty")
        for name in ("level", "language"):
            if name in sent and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be cleared")
        return self


def _read_meta(storage: FileStorage, slug: str) -> dict[str, Any]:
    key = meta_key(slug)
    if not storage.exists(key):
        return {}
    try:
        data = json.loads(storage.read_bytes(key))
    except (ValueError, UnicodeDecodeError):
        logger.warning("ignoring unreadable %s", key)
        return {}
    return data if isinstance(data, dict) else {}


def _editable(course: dict[str, Any], meta: Mapping[str, Any], slug: str) -> dict[str, Any]:
    return {
        "slug": slug,
        "title": course.get("title"),
        "subtitle": meta.get("subtitle"),
        "description": meta.get("description"),
        "level": course.get("level"),
        "language": course.get("language"),
        "program_name": course.get("program_name"),
        "updated_at": course.get("updated_at"),
    }


def _load_raw_course(storage: FileStorage, slug: str) -> dict[str, Any] | None:
    key = course_key(slug)
    if not storage.exists(key):
        return None
    raw = json.loads(storage.read_bytes(key))
    if not isinstance(raw, dict):
        raise ValueError("course.json is not an object")
    return raw


def _update_course(storage: FileStorage, slug: str, body: CourseUpdateRequest) -> dict[str, Any] | None:
    raw = _load_raw_course(storage, slug)
    if raw is None:
        return None
    changes = body.model_dump(exclude_unset=True)
    course_changes = {k: v for k, v in changes.items() if k in ("title", "level", "language")}
    meta_changes = {k: (v or None) for k, v in changes.items() if k in ("subtitle", "description")}

    meta = _read_meta(storage, slug)
    if course_changes:
        # Edit the stored document in place so every other key (and its exact value) is kept.
        updated = {**raw, **course_changes, "updated_at": utc_now().isoformat()}
        Course.model_validate(updated)  # never write a course.json the pipeline cannot read
        storage.save(course_key(slug), json.dumps(updated, indent=2, ensure_ascii=False).encode("utf-8"))
        raw = updated
    if meta_changes:
        meta = {**meta, **meta_changes}
        storage.save(meta_key(slug), json.dumps(meta, indent=2, ensure_ascii=False).encode("utf-8"))
    return _editable(raw, meta, slug)


def _get_editable(storage: FileStorage, slug: str) -> dict[str, Any] | None:
    raw = _load_raw_course(storage, slug)
    return None if raw is None else _editable(raw, _read_meta(storage, slug), slug)


@router.get("/{slug}/meta")
async def get_course_meta(
    slug: Annotated[str, Path(max_length=255)],
    user: AuthUser = Depends(require_user(STUDIO)),
    storage: FileStorage = Depends(get_storage),
) -> dict[str, Any]:
    """The editable metadata (what ``PATCH /api/courses/{slug}`` changes)."""
    slug = safe_slug(slug)
    try:
        data = await run_in_threadpool(_get_editable, storage, slug)
    except StorageError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "course storage unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "stored course.json is unreadable") from exc
    if data is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "course not found")
    return data


@router.patch("/{slug}")
async def update_course(
    slug: Annotated[str, Path(max_length=255)],
    body: CourseUpdateRequest,
    request: Request,
    user: AuthUser = Depends(require_user(STUDIO)),
    storage: FileStorage = Depends(get_storage),
) -> dict[str, Any]:
    """Edit title / subtitle / description / level / language; everything else is kept.

    Role check only (Authors and Admins), as before: no owner check, because courses
    generated outside the API have no owning run (design.md C8, open question 4).
    """
    slug = safe_slug(slug)
    try:
        data = await run_in_threadpool(_update_course, storage, slug, body)
    except StorageError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "course storage unavailable") from exc
    except ValidationError as exc:
        # The edit is valid on its own but the resulting course.json would not be.
        raise HTTPException(HTTP_422, "the update would make course.json invalid") from exc
    except ValueError as exc:  # json.JSONDecodeError is a ValueError
        raise HTTPException(status.HTTP_409_CONFLICT, "stored course.json is unreadable") from exc
    if data is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "course not found")
    fields = sorted(body.model_fields_set)
    logger.info("course %s metadata updated by %s: %s", slug, user.id, fields)
    await ce.audit_course_edit(
        request.app.state, ce.ACTION_COURSE_EDITED, actor_id=user.id, slug=slug, details={"fields": fields}
    )
    return data


# ============================================================ course edits (C8)

LESSON_ID_PATTERN = r"^s\d{2}e\d{2}$"
_LESSON_ID = re.compile(LESSON_ID_PATTERN)
MAX_LESSON_SUMMARY = 2000
MAX_INSTRUCTIONS = 4000
MIN_INSTRUCTIONS = 10
MAX_OUTCOMES = 20
VoiceNameText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
TitleText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TITLE)]
SummaryText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_LESSON_SUMMARY)]
OutcomeId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
_SECTION_REF = re.compile(r"^s?0*(\d{1,2})$")


def _edit_refused(exc: ce.EditRefused) -> HTTPException:
    return HTTPException(exc.status, exc.message)


def _edit_context(
    storage: FileStorage, state_manager: StateManager, slug: str
) -> tuple[dict[str, Any], Course, ce.CourseRuns] | None:
    raw = _load_raw_course(storage, slug)
    if raw is None:
        return None
    course = Course.model_validate(raw)
    return raw, course, ce.course_runs(state_manager, slug)


async def _load_for_edit(
    slug: str, user: AuthUser, storage: FileStorage, state_manager: StateManager, *, require_owner: bool = True
) -> tuple[dict[str, Any], Course, ce.CourseRuns]:
    """The stored course and its runs; 404 when missing, 403 unless the caller owns it or is an Admin."""
    try:
        loaded = await run_in_threadpool(_edit_context, storage, state_manager, slug)
    except StorageError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "course storage unavailable") from exc
    except StateStoreError as exc:
        logger.error("run store unavailable: %s", exc)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "run store unavailable") from exc
    except ValueError as exc:  # unreadable JSON or a course.json that no longer validates
        raise HTTPException(status.HTTP_409_CONFLICT, "stored course.json is unreadable") from exc
    if loaded is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "course not found")
    if require_owner and not loaded[2].may_edit(user.id, is_admin=user.is_admin):
        logger.info("course edit on %s refused for %s: not the owner", slug, user.id)
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only the course owner or an Admin can edit this course")
    return loaded


def _editable_run(runs: ce.CourseRuns) -> tuple[GenerationRun, dict[str, Any]]:
    try:
        return ce.require_editable(runs)
    except ce.EditRefused as exc:
        raise _edit_refused(exc) from exc


async def _queue_edit_run(
    state_manager: StateManager, launcher: RunLauncher, run: GenerationRun, state: dict[str, Any],
    completed: list[str], *, undo: Any = None,
) -> None:  # fmt: skip
    """Save the queued edit run, then start it (``approve`` resumes it after its last completed phase)."""
    try:
        await run_in_threadpool(lambda: state_manager.save(run, state, completed=completed, now=run.created_at))
    except StateStoreError as exc:
        if undo is not None:
            await run_in_threadpool(undo)  # no run, so no change either
        logger.error("cannot queue course edit run: %s", exc)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "run store unavailable") from exc
    assert run.id is not None
    launcher.approve(run.id)


def _save_course(storage: FileStorage, slug: str, doc: Mapping[str, Any]) -> Callable[[], None]:
    """Write ``course.json``; returns a function that puts the previous bytes back."""
    key = course_key(slug)
    before = storage.read_bytes(key)
    storage.save(key, json.dumps(doc, indent=2, ensure_ascii=False).encode("utf-8"))
    return lambda: storage.save(key, before)


# ---------------------------------------------------------------- voice change


class VoiceChangeRequest(BaseModel):
    """``POST /api/courses/{slug}/voice``: an estimate first; ``confirm`` + ``estimate_id`` queues the change."""

    model_config = ConfigDict(extra="forbid")

    voice_profile_id: Annotated[UUID, Field(json_schema_extra={"maxLength": 36})] | None = None
    voice_name: VoiceNameText | None = None
    voice_version: int | None = Field(default=None, ge=1, le=10000)
    confirm: bool = False
    estimate_id: Annotated[UUID, Field(json_schema_extra={"maxLength": 36})] | None = None
    # C6: typing the phrase shown in the estimate rewrites talk-only hands-on scripts first.
    rewrite_talk_only_phrase: str | None = Field(default=None, max_length=600)

    @model_validator(mode="after")
    def _one_voice(self) -> VoiceChangeRequest:
        if (self.voice_profile_id is None) == (self.voice_name is None):
            raise ValueError("give voice_profile_id or voice_name")
        if self.voice_version is not None and self.voice_name is None:
            raise ValueError("voice_version goes with voice_name")
        if self.confirm and self.estimate_id is None:
            raise ValueError("confirm needs the estimate_id of a voice-change estimate")
        return self


async def _resolve_voice(body: VoiceChangeRequest, user: AuthUser, repos: VoiceRepos) -> Any:
    """The caller's profile (an Admin may name anyone's by id); 404 for unknown or foreign profiles."""
    if body.voice_profile_id is not None:
        profile = await repos.profiles.get(body.voice_profile_id)
        if profile is None or (profile.owner_id != user.id and not user.is_admin):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "voice profile not found")
        return profile
    assert body.voice_name is not None
    wanted = body.voice_name.casefold()
    matches = [p for p in await repos.profiles.list_by_owner(user.id) if str(p.name).strip().casefold() == wanted]
    if body.voice_version is not None:
        matches = [p for p in matches if p.version == body.voice_version]
    if not matches:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "voice profile not found")
    active = [p for p in matches if p.status == "active"]
    if len(active) > 1:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "several active versions have this name; pass voice_version or voice_profile_id"
        )
    return active[0] if active else matches[0]  # an inactive match is refused with its status below


def _check_voice(profile: Any, slug: str, config: AppConfig) -> None:
    """Refuse (422) a profile that cannot narrate this course right now. No stock fallback exists."""
    if profile.status != "active":
        raise HTTPException(
            HTTP_422, f"voice profile '{profile.name}' version {profile.version} is {profile.status}, not active"
        )
    if config.profile != "test":
        from types import SimpleNamespace

        from luim.orchestrator.phases import is_fake_voice
        from luim.voice_engine.providers.registry import narration_provider_name

        # The provider narration would use for this profile (an ElevenLabs-linked voice stays on ElevenLabs).
        if is_fake_voice(profile, SimpleNamespace(name=narration_provider_name(config, profile))):
            raise HTTPException(
                HTTP_422,
                "this voice was made with the offline test provider (a tone, not a voice); "
                "re-enrol with ElevenLabs/XTTS",
            )
    from luim.agents.voice_producer import check_voice_ready
    from luim.voice_engine.errors import VoiceEngineError

    try:
        check_voice_ready(profile, None, slug)
    except VoiceEngineError as exc:
        raise HTTPException(HTTP_422, f"voice profile cannot narrate this course: {exc}") from exc


def _voice_estimate(
    storage: FileStorage, slug: str, course: Course, profile: Any, config: AppConfig, user_id: str,
    base: GenerationRun,
) -> dict[str, Any]:  # fmt: skip
    from luim.agents.voice_producer import read_narrator

    size = ce.narration_size(storage, slug, course)
    provider = str(profile.provider)
    elevenlabs = provider == ce.ELEVENLABS
    credits = size.characters if elevenlabs else 0  # ElevenLabs bills 1 credit per character
    usd = ce.narration_usd(config, provider, size.characters)
    cap = config.voice.elevenlabs.credit_cap if elevenlabs else None
    now = utc_now()
    estimate: dict[str, Any] = {
        "estimate_id": str(uuid4()),
        "kind": "voice",
        "slug": slug,
        "voice_profile_id": str(profile.id),
        "voice_name": str(profile.name),
        "voice_version": int(profile.version),
        "provider": provider,
        "requested_by": user_id,
        "base_run_id": str(base.id),
        "current_narrator": ce.narrator_summary(read_narrator(storage, slug)),
        "characters": size.characters,
        "elevenlabs_credits": credits,
        # Never invented: USD only when voice.stock_voice.usd_per_1k_chars prices this provider.
        "usd": str(usd) if usd is not None else None,
        "usd_known": usd is not None,
        "credit_cap": cap,
        "within_credit_cap": cap is None or credits <= cap,
        "lessons": len(course.lessons),
        "lessons_with_scripts": len(size.scripted),
        "lessons_without_scripts": list(size.unscripted),
        "talk_only_hands_on": ce.talk_only_check(storage, slug, config),
        "created_at": now.isoformat(),
        "expires_at": ce.estimate_expiry(now).isoformat(),
        "confirm_required": True,
    }
    ce.save_estimate(storage, slug, estimate)
    return estimate


@router.get("/{slug}/voice")
async def get_course_voice(
    slug: Annotated[str, Path(max_length=255)],
    user: AuthUser = Depends(require_user(STUDIO)),
    storage: FileStorage = Depends(get_storage),
    state_manager: StateManager = Depends(get_state_manager),
) -> dict[str, Any]:
    """The course's current narrator (``narration/narrator.json``) and whether the caller may edit it."""
    from luim.agents.voice_producer import read_narrator

    slug = safe_slug(slug)
    _, _, runs = await _load_for_edit(slug, user, storage, state_manager, require_owner=False)
    try:
        narrator = await run_in_threadpool(read_narrator, storage, slug)
    except StorageError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "course storage unavailable") from exc
    blocked: str | None = None
    try:
        ce.require_editable(runs)
    except ce.EditRefused as exc:
        blocked = exc.message
    base_voice = runs.base[0].params.get("voice_profile_id") if runs.base is not None else None
    return {
        "slug": slug,
        "narrator": ce.narrator_summary(narrator),
        "run_voice_profile_id": base_voice if isinstance(base_voice, str) else None,
        "can_edit": runs.may_edit(user.id, is_admin=user.is_admin),
        "edit_blocked_reason": blocked,
    }


@router.post("/{slug}/voice")
async def change_course_voice(
    slug: Annotated[str, Path(max_length=255)],
    body: VoiceChangeRequest,
    request: Request,
    response: Response,
    user: AuthUser = Depends(require_user(STUDIO)),
    config: AppConfig = Depends(get_config),
    repos: VoiceRepos = Depends(get_repos),
    storage: FileStorage = Depends(get_storage),
    state_manager: StateManager = Depends(get_state_manager),
    launcher: RunLauncher = Depends(get_run_launcher),
) -> dict[str, Any]:
    """Change the narration voice: estimate (200), then ``confirm`` (202, a run from EXECUTE)."""
    slug = safe_slug(slug)
    _, course, runs = await _load_for_edit(slug, user, storage, state_manager)
    profile = await _resolve_voice(body, user, repos)
    _check_voice(profile, slug, config)
    base, base_state = _editable_run(runs)

    if not body.confirm:
        try:
            return await run_in_threadpool(_voice_estimate, storage, slug, course, profile, config, user.id, base)
        except StorageError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "course storage unavailable") from exc

    assert body.estimate_id is not None
    try:
        estimate = await run_in_threadpool(ce.load_estimate, storage, slug, body.estimate_id)
    except StorageError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "course storage unavailable") from exc
    if (
        estimate is None
        or estimate.get("kind") != "voice"
        or estimate.get("voice_profile_id") != str(profile.id)
        or estimate.get("requested_by") != user.id
        or estimate.get("base_run_id") != str(base.id)
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "the estimate is unknown, expired or for another voice; ask for a new estimate"
        )
    if not estimate.get("within_credit_cap", True):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"the change needs {estimate.get('elevenlabs_credits')} ElevenLabs credits, more than "
            f"voice.elevenlabs.credit_cap ({estimate.get('credit_cap')}); raise the cap to approve it",
        )
    talk_only = estimate.get("talk_only_hands_on") or {}
    stale = [str(x) for x in talk_only.get("lesson_ids") or []]
    phrase = talk_only.get("confirmation_phrase")
    force = bool(stale) and bool(phrase) and (body.rewrite_talk_only_phrase or "").strip() == phrase
    declined = stale if stale and not force else []
    run, state, completed = ce.build_edit_run(
        base, base_state, kind="voice_change", requested_by=user.id, voice_profile_id=str(profile.id),
        force_scripts=force, extra={"estimate_id": str(body.estimate_id), "talk_only_declined": declined},
    )
    if declined:
        run.log(
            f"talk-only hands-on lessons kept unpublished: {', '.join(declined)} "
            "(talk-only hands-on lesson; script rewrite declined)",
            level="WARNING", lesson_ids=declined,
        )
    await _queue_edit_run(state_manager, launcher, run, state, completed)
    await run_in_threadpool(ce.drop_estimate, storage, slug, body.estimate_id)
    await ce.audit_course_edit(
        request.app.state, ce.ACTION_VOICE_CHANGED, actor_id=user.id, slug=slug,
        details={
            "old_voice": estimate.get("current_narrator"),
            "new_voice_profile_id": str(profile.id),
            "run_id": str(run.id),
            "estimate_id": str(body.estimate_id),
            "characters": int(estimate.get("characters") or 0),
            "force_scripts": force,
        },
    )
    logger.info("course %s voice change to %s queued by %s (run %s)", slug, profile.id, user.id, run.id)
    response.status_code = status.HTTP_202_ACCEPTED
    return {
        **ce.run_links(run.id),
        "slug": slug,
        "voice_profile_id": str(profile.id),
        "force_scripts": force,
        "talk_only_declined": declined,
    }


# ---------------------------------------------------------------- add content


class LessonDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: TitleText
    summary: SummaryText | None = None
    type: LessonType = "theory"
    duration_minutes: int = Field(default=10, ge=MIN_LESSON_MINUTES, le=MAX_LESSON_MINUTES)
    learning_outcome_ids: list[OutcomeId] = Field(default_factory=list, max_length=MAX_OUTCOMES)

    def spec(self) -> ce.LessonSpec:
        return ce.LessonSpec(
            title=self.title, summary=self.summary or None, type=self.type,
            duration_minutes=self.duration_minutes, learning_outcome_ids=tuple(self.learning_outcome_ids),
        )


class NewSectionDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: TitleText
    summary: SummaryText | None = None
    project_title: TitleText | None = None
    project_brief: SummaryText | None = None


class AddLessonsRequest(BaseModel):
    """``POST /api/courses/{slug}/lessons``: one lesson (top-level fields) and/or ``lessons[]``.

    ``section_id`` is an existing section (season) number (``3`` or ``"s03"``); ``new_section``
    adds a section before the capstone and needs 4-8 lessons.
    """

    model_config = ConfigDict(extra="forbid")

    section_id: int | None = Field(default=None, ge=1, le=MAX_TOTAL_SEASONS - 1)
    new_section: NewSectionDraft | None = None
    title: TitleText | None = None
    summary: SummaryText | None = None
    type: LessonType = "theory"
    duration_minutes: int = Field(default=10, ge=MIN_LESSON_MINUTES, le=MAX_LESSON_MINUTES)
    learning_outcome_ids: list[OutcomeId] = Field(default_factory=list, max_length=MAX_OUTCOMES)
    lessons: list[LessonDraft] = Field(default_factory=list, max_length=MAX_LESSONS_PER_SEASON)

    @field_validator("section_id", mode="before")
    @classmethod
    def _section_ref(cls, value: Any) -> Any:
        if isinstance(value, str):
            m = _SECTION_REF.fullmatch(value.strip().lower())
            return int(m.group(1)) if m else value
        return value

    @model_validator(mode="after")
    def _shape(self) -> AddLessonsRequest:
        if (self.section_id is None) == (self.new_section is None):
            raise ValueError("give section_id (an existing section number) or new_section")
        lesson_fields = {"summary", "type", "duration_minutes", "learning_outcome_ids"} & self.model_fields_set
        if self.title is None and lesson_fields:
            raise ValueError("title is required for the lesson")
        if self.title is None and not self.lessons:
            raise ValueError("add at least one lesson (title, or lessons[])")
        return self

    def drafts(self) -> list[ce.LessonSpec]:
        out: list[ce.LessonSpec] = []
        if self.title is not None:
            out.append(
                LessonDraft(
                    title=self.title, summary=self.summary, type=self.type,
                    duration_minutes=self.duration_minutes, learning_outcome_ids=self.learning_outcome_ids,
                ).spec()
            )
        out.extend(d.spec() for d in self.lessons)
        return out

    def section(self) -> ce.SectionSpec | None:
        s = self.new_section
        if s is None:
            return None
        return ce.SectionSpec(title=s.title, summary=s.summary, project_title=s.project_title,
                              project_brief=s.project_brief)  # fmt: skip


def _first_error(exc: ValidationError) -> str:
    errors = exc.errors()
    return str(errors[0].get("msg", "invalid")) if errors else "invalid"


@router.post("/{slug}/lessons", status_code=status.HTTP_202_ACCEPTED)
async def add_course_lessons(
    slug: Annotated[str, Path(max_length=255)],
    body: AddLessonsRequest,
    request: Request,
    user: AuthUser = Depends(require_user(STUDIO)),
    storage: FileStorage = Depends(get_storage),
    state_manager: StateManager = Depends(get_state_manager),
    launcher: RunLauncher = Depends(get_run_launcher),
) -> dict[str, Any]:
    """Append lessons to a section (or a new section) and start a run limited to them."""
    slug = safe_slug(slug)
    raw, _, runs = await _load_for_edit(slug, user, storage, state_manager)
    base, base_state = _editable_run(runs)

    def apply() -> tuple[GenerationRun, dict[str, Any], list[str], list[str], int, Callable[[], None]]:
        doc, ids, number = ce.add_lessons(raw, body.drafts(), section_number=body.section_id,
                                          new_section=body.section())  # fmt: skip
        undo = _save_course(storage, slug, doc)
        run, state, completed = ce.build_edit_run(
            base, base_state, kind="add_lessons", requested_by=user.id, lesson_ids=ids,
            extra={"section": number, "new_section": body.new_section is not None},
        )
        return run, state, completed, ids, number, undo

    try:
        run, state, completed, ids, number, undo = await run_in_threadpool(apply)
    except ce.EditRefused as exc:
        raise _edit_refused(exc) from exc
    except ValidationError as exc:
        raise HTTPException(HTTP_422, f"the new lessons would make course.json invalid: {_first_error(exc)}") from exc
    except StorageError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "course storage unavailable") from exc
    await _queue_edit_run(state_manager, launcher, run, state, completed, undo=undo)
    await ce.audit_course_edit(
        request.app.state, ce.ACTION_CONTENT_ADDED, actor_id=user.id, slug=slug,
        details={"kind": "add_lessons", "lesson_ids": ids, "section": number,
                 "new_section": body.new_section is not None, "run_id": str(run.id)},
    )  # fmt: skip
    logger.info("course %s: lessons %s added by %s (run %s)", slug, ids, user.id, run.id)
    return {
        **ce.run_links(run.id),
        "slug": slug,
        "lesson_ids": ids,
        "lesson_id": ids[0] if len(ids) == 1 else None,
        "section": number,
    }


class LessonContentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instructions: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=MIN_INSTRUCTIONS, max_length=MAX_INSTRUCTIONS)
    ]


@router.post("/{slug}/lessons/{lesson_id}/content", status_code=status.HTTP_202_ACCEPTED)
async def extend_course_lesson(
    slug: Annotated[str, Path(max_length=255)],
    lesson_id: Annotated[str, Path(max_length=64)],
    body: LessonContentRequest,
    request: Request,
    user: AuthUser = Depends(require_user(STUDIO)),
    storage: FileStorage = Depends(get_storage),
    state_manager: StateManager = Depends(get_state_manager),
    launcher: RunLauncher = Depends(get_run_launcher),
) -> dict[str, Any]:
    """Extend one lesson: its script is rewritten with the additions, then re-narrated and re-rendered.

    The instructions are added to the lesson's summary in ``course.json``. The summary is part
    of the lesson fingerprint, so the run limited to this lesson writes a new script (the old
    one is kept under ``script_revisions/``) and regenerates that lesson's narration, video
    and QA only. (``Scriptwriter.revise`` / ``revise_markdown`` only rewrite shots flagged by
    the accuracy review, within +-20 % of their length, so they cannot add content.)
    """
    slug = safe_slug(slug)
    if not isinstance(lesson_id, str) or not _LESSON_ID.fullmatch(lesson_id):
        raise HTTPException(HTTP_422, "invalid lesson id")
    raw, course, runs = await _load_for_edit(slug, user, storage, state_manager)
    if course.lesson(lesson_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "lesson not found")
    base, base_state = _editable_run(runs)

    def apply() -> tuple[GenerationRun, dict[str, Any], list[str], str | None, Callable[[], None]]:
        doc = ce.extend_lesson(raw, lesson_id, body.instructions)
        backup = ce.keep_script_revision(storage, slug, lesson_id)
        undo = _save_course(storage, slug, doc)
        run, state, completed = ce.build_edit_run(
            base, base_state, kind="extend_lesson", requested_by=user.id, lesson_ids=[lesson_id],
            extra={"previous_script": backup},
        )
        return run, state, completed, backup, undo

    try:
        run, state, completed, backup, undo = await run_in_threadpool(apply)
    except ce.EditRefused as exc:
        raise _edit_refused(exc) from exc
    except ValidationError as exc:
        raise HTTPException(HTTP_422, f"the change would make course.json invalid: {_first_error(exc)}") from exc
    except StorageError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "course storage unavailable") from exc
    await _queue_edit_run(state_manager, launcher, run, state, completed, undo=undo)
    await ce.audit_course_edit(
        request.app.state, ce.ACTION_CONTENT_ADDED, actor_id=user.id, slug=slug,
        details={"kind": "extend_lesson", "lesson_ids": [lesson_id], "run_id": str(run.id),
                 "previous_script": backup},
    )  # fmt: skip
    logger.info("course %s: lesson %s extended by %s (run %s)", slug, lesson_id, user.id, run.id)
    return {**ce.run_links(run.id), "slug": slug, "lesson_ids": [lesson_id], "previous_script": backup}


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


_ANSWER_BANK_PATH = re.compile(r"assessments/(?:practice_exam|question-bank-[^/]+)\.json")


def _canonical_asset(path: str) -> str:
    """Lower-case, with trailing dots and spaces dropped from every segment.

    Windows strips those characters from names, so ``practice_exam.json.`` and
    ``assessments./practice_exam.json`` open the stored file ``practice_exam.json``.
    """
    return "/".join(segment.rstrip(". ").lower() for segment in path.split("/"))


def is_restricted_asset(path: str) -> bool:
    """Answer keys and QA artefacts are admin-only.

    Single rule for the course file route, the asset index and media signing (``is_admin_only``).
    Covers the practice exam and the season question banks under ``assessments/``.
    """
    lowered = _canonical_asset(path)
    return (
        "solution" in lowered
        or lowered.startswith("qa/")
        or lowered.startswith("assessments/solutions")
        or _ANSWER_BANK_PATH.fullmatch(lowered) is not None
    )


_SANDBOX_SPEC_PATH = re.compile(r"^sandboxes/[^/]+\.json$")
# Success messages of `check <name> true "<message>"` calls (same regex as the frontend's
# validatorChecks); failure messages are skipped, they often spell out the answer.
_VALIDATOR_CHECK = re.compile(r"\bcheck\s+[\w.-]+\s+true\s+\"([^\"\n]+)\"")
_PUBLIC_VALIDATOR_KEYS = ("id", "filename", "timeout_seconds")


def is_sandbox_spec(path: str) -> bool:
    """``sandboxes/<lesson>.json``: lab specs that embed the answer key and validator scripts."""
    return bool(_SANDBOX_SPEC_PATH.fullmatch(_canonical_asset(path)))


def validator_checks(validator: Mapping[str, Any]) -> list[str]:
    """Human-readable checks of a validator: explicit description/checks, else the script's passing messages."""
    description = validator.get("description")
    explicit = [description] if isinstance(description, str) and description.strip() else []
    checks = validator.get("checks")
    if isinstance(checks, list):
        explicit += [c for c in checks if isinstance(c, str) and c.strip()]
    if explicit:
        return explicit
    script = validator.get("content")
    if not isinstance(script, str):
        script = validator.get("script") if isinstance(validator.get("script"), str) else ""
    out: list[str] = []
    for match in _VALIDATOR_CHECK.finditer(script):
        msg = match.group(1).strip()
        if msg and msg not in out:
            out.append(msg)
    return out


def redact_sandbox_spec(spec: Mapping[str, Any]) -> dict[str, Any]:
    """Learner view of a sandbox spec: no reference solution, validators reduced to metadata + checks."""
    public = {k: v for k, v in spec.items() if k not in ("reference_solution", "validators")}
    validators = spec.get("validators")
    if isinstance(validators, list):
        public["validators"] = [
            {**{k: v[k] for k in _PUBLIC_VALIDATOR_KEYS if k in v}, "checks": validator_checks(v)}
            for v in validators if isinstance(v, Mapping)
        ]
    return public


def media_type_for(path: str) -> str:
    ext = path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
    return MEDIA_TYPES.get(ext, DEFAULT_MEDIA_TYPE)


def is_learner_answer_document(path: str) -> bool:
    """A JSON document a non-Admin reads with answer fields removed: a quiz file or the course document.

    Matches the canonical spelling, so case and trailing-dot variants that the file system resolves to
    the same stored file are covered too. Quiz files include the language subfolders.
    """
    lowered = _canonical_asset(path)
    if lowered == "spec/course.json":
        return True
    return lowered.startswith("quizzes/") and lowered.endswith(".json")


# ``Course.QuizQuestion`` stores its answer key as ``answers`` while learner quiz files
# use the assessment field names handled by ``strip_answer_fields``.  Both shapes are
# answer data when they occur inside a quiz question.
_COURSE_QUIZ_ANSWER_FIELDS = frozenset({"answers"})


def _strip_quiz_question(value: Any) -> Any:
    """Remove assessment and course-model answer fields from one quiz question."""
    value = strip_answer_fields(value)
    if isinstance(value, dict):
        return {key: child for key, child in value.items() if key not in _COURSE_QUIZ_ANSWER_FIELDS}
    return value


def _strip_season_quiz(season: Any) -> Any:
    """A season object with answer fields removed from its ``quiz.questions`` only.

    Every other key of the season, and every other key of its quiz, stays as it is.
    """
    if not isinstance(season, dict) or not isinstance(season.get("quiz"), dict):
        return season
    quiz = season["quiz"]
    questions = quiz.get("questions")
    if not isinstance(questions, list):
        # Not the expected shape: strip answer fields from the quiz object, but do not
        # touch sibling season data such as project or practice rubrics.
        return {**season, "quiz": _strip_quiz_question(quiz)}
    return {**season, "quiz": {**quiz, "questions": [_strip_quiz_question(q) for q in questions]}}


def strip_course_quiz_answers(course: Any) -> Any:
    """Copy of ``course.json`` with the answer fields removed from its quiz questions only (Req 13.3).

    The quiz questions are the ``quiz.questions`` lists of the seasons. Project rubrics, practice
    rubrics and their explanations are not quiz questions, so they stay. Every other key stays too.
    """
    if not isinstance(course, dict):
        # Not the expected shape: strip everywhere, fail closed.
        return strip_answer_fields(course)
    seasons = course.get("seasons")
    if not isinstance(seasons, list):
        return course
    return {**course, "seasons": [_strip_season_quiz(season) for season in seasons]}


def strip_quiz_file_answers(quiz_file: Any) -> Any:
    """Copy of a Learner_Quiz_File with the answer fields removed from its questions (Req 13.3).

    The questions are the top-level ``questions`` list of the file. A file without that list does not
    have the expected shape, so the whole file goes through ``strip_answer_fields``.
    """
    questions = quiz_file.get("questions") if isinstance(quiz_file, dict) else None
    if not isinstance(questions, list):
        return _strip_quiz_question(quiz_file)
    return {**quiz_file, "questions": [_strip_quiz_question(q) for q in questions]}


def strip_answer_document(data: bytes, path: str) -> bytes:
    """Parse a stored learner JSON document, remove its quiz answer fields, and serialise it again.

    ``spec/course.json`` goes through :func:`strip_course_quiz_answers`; a quiz file goes through
    :func:`strip_quiz_file_answers`. The raw bytes are never returned. Unreadable JSON answers 409.
    """
    try:
        document = json.loads(data)
    except ValueError as exc:  # json.JSONDecodeError and UnicodeDecodeError
        raise HTTPException(status.HTTP_409_CONFLICT, "stored course document is unreadable") from exc
    if _canonical_asset(path) == "spec/course.json":
        document = strip_course_quiz_answers(document)
    else:
        document = strip_quiz_file_answers(document)
    return json.dumps(document, ensure_ascii=False).encode("utf-8")


@router.get("/{slug}/files/{path:path}")
async def get_course_file(
    slug: Annotated[str, Path(max_length=255)],
    path: Annotated[str, Path(max_length=512)],
    user: AuthUser = Depends(require_user(COURSE_CONTENT)),
    config: AppConfig = Depends(get_config),
    storage: FileStorage = Depends(get_storage),
) -> Response:
    """One stored course file, through a signed media URL (Req 7.6).

    Stored bytes are never streamed from here: the answer is a ``307`` to
    ``/api/media/f/<key>?u=&exp=&sig=`` (valid ``access.signed_url_ttl_minutes``),
    which ``fetch``/``<video>`` follow. The learner views of a sandbox spec, of a
    quiz file and of ``spec/course.json`` are derived (answer fields removed), so
    they are returned directly (Req 13.3). Admins always get the stored bytes.
    """
    slug = safe_slug(slug)
    path = safe_asset_path(path)
    if is_restricted_asset(path) and not user.is_admin:
        # 404 rather than 403: do not confirm that an answer key exists.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
    lesson_id = lesson_id_of(path)
    if lesson_id is not None and user.role not in STUDIO.roles:
        # A lesson that failed quality checks is unavailable for playback (Req 32.6);
        # Authors and Admins still reach it for review.
        try:
            failed = await run_in_threadpool(read_lesson_status, storage, slug)
        except StorageError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "course storage unavailable") from exc
        if lesson_id in failed:
            raise HTTPException(status.HTTP_409_CONFLICT, QUALITY_FAILED_MESSAGE)
    key = f"{COURSES_PREFIX}/{slug}/{path}"
    media_type = media_type_for(path)
    redact = is_sandbox_spec(path) and not user.is_admin
    strip = is_learner_answer_document(path) and not user.is_admin
    try:
        if not await run_in_threadpool(storage.exists, key):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
        if redact or strip:
            data = await run_in_threadpool(storage.read_bytes, key)
    except StorageError as exc:
        raise HTTPException(HTTP_422, "invalid file path") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found") from exc

    if strip:
        # Quiz answers stay on disk; a non-Admin gets the document with them removed (Req 13.3, 13.4).
        body = strip_answer_document(data, path)
        headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=300"}
        return Response(content=body, media_type=media_type, headers=headers)

    if not redact:
        try:
            signed = signer_from_config(config).sign(key, user.id)
        except SigningKeyMissingError as exc:
            logger.error("media signing unavailable: %s", exc)
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "media signing unavailable") from exc
        except ValueError as exc:  # key or user id outside the signable charset
            raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found") from exc
        # The signed URL carries the signature: keep it out of caches and Referer headers.
        return RedirectResponse(
            signed.url,
            status_code=status.HTTP_307_TEMPORARY_REDIRECT,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    # Non-admins never get the stored spec verbatim: it holds the answer key
    # (reference_solution) and the validator scripts.
    try:
        spec = json.loads(data)
    except ValueError as exc:  # json.JSONDecodeError / UnicodeDecodeError
        raise HTTPException(status.HTTP_409_CONFLICT, "stored sandbox spec is unreadable") from exc
    if not isinstance(spec, dict):
        raise HTTPException(status.HTTP_409_CONFLICT, "stored sandbox spec is unreadable")
    body = json.dumps(redact_sandbox_spec(spec), ensure_ascii=False).encode("utf-8")
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=300"}
    return Response(content=body, media_type=media_type, headers=headers)
