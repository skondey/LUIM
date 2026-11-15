"""Course edits after creation (spec ``author-voice-and-video-quality-fix``, defect C8; bugfix 2.31-2.34).

Helpers for the edit routes in :mod:`ddi_ai.api.routers.courses`. Nothing here talks HTTP;
refusals raise :class:`EditRefused` with the status the route answers.

Ownership
    A course belongs to ``run.params["owner_id"]`` of its generation runs: the runs whose
    checkpoint state names the course (``state["spec"|"execute"]["course_slug"]``), the same
    rule the run endpoints use. Admins may edit every course; Authors only their own. A course
    with no run that names it (imported, or generated from the CLI without an owner) can be
    edited by Admins only.

Edit runs
    An edit never changes the course's original run. :func:`build_edit_run` copies that run's
    planning state (UNDERSTAND .. SPEC) into a new ``queued`` run that continues at EXECUTE,
    with ``run.params["lesson_ids"]`` limiting the work to the changed lessons (add lesson,
    extend lesson) or the whole course (voice change, which re-narrates every lesson: the
    narration fingerprint includes the voice). The route saves it and hands it to
    ``RunLauncher.approve``, which resumes a checkpointed run after its last completed phase
    with the review gates granted (the owner confirmed the edit; QA still gates publishing,
    and a run limited to some lessons never publishes, see ``VerifyHandler``). The copy keeps
    the run's owner, options, voice and cost cap; Credits state (``billing_pause`` /
    ``billing_settlement``) is dropped.

Estimates (voice change)
    ``POST /api/courses/{slug}/voice`` answers an estimate first: narration characters of the
    stored scripts, ElevenLabs credits (1 per character), and USD only when
    ``voice.stock_voice.usd_per_1k_chars`` prices the profile's provider (no price is
    assumed). The estimate is stored outside ``courses/`` (``edits/courses/<slug>/<id>.json``,
    never listed or served by the course routes) and must be confirmed within
    :data:`ESTIMATE_TTL` by the same caller.

Audit
    ``course.edited`` / ``course.voice_changed`` / ``course.content_added`` go to
    ``app.state.course_audit`` (async ``append(AuditEntry)``), else to ``app.state.voice_audit``
    (the platform Audit_Log in production, see ``ddi_ai.api.wiring``); with neither the entry
    is skipped with a debug log. A failed audit write is logged at ERROR and does not undo the
    edit (the files are already written).
"""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from ddi_ai.billing.run_meter import PAUSE_PARAM, SETTLEMENT_PARAM, is_metered_params
from ddi_ai.models.base import utc_now
from ddi_ai.models.course import (
    MAX_LESSONS_PER_SEASON,
    MAX_TOTAL_SEASONS,
    MIN_LESSONS_PER_SEASON,
    Course,
    Lesson,
    Project,
    Quiz,
    Season,
)
from ddi_ai.models.run import GenerationRun, RunMode
from ddi_ai.security.audit import AuditEntry
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

COURSE_AUDIT_STATE_ATTR = "course_audit"
FALLBACK_AUDIT_STATE_ATTR = "voice_audit"  # ddi_ai.api.voice_data: the platform Audit_Log in production
ACTION_COURSE_EDITED = "course.edited"
ACTION_VOICE_CHANGED = "course.voice_changed"
ACTION_CONTENT_ADDED = "course.content_added"

EDIT_PARAM = "course_edit"  # run.params["course_edit"]: {"kind", "requested_by", "base_run_id", ...}
EDIT_RESUME_PHASE = "execute"
ESTIMATE_TTL = timedelta(minutes=30)
ACTIVE_RUN_STATUSES = frozenset({"queued", "running"})
ELEVENLABS = "elevenlabs"
# Params of the source run that an edit run must not inherit.
_DROPPED_PARAMS = frozenset({PAUSE_PARAM, SETTLEMENT_PARAM, "lesson_ids", "force_scripts", EDIT_PARAM})
_AUDIT_ID_MAX = 64  # audit_log.target_id is VARCHAR(64)

AuditAppend = Callable[[AuditEntry], Awaitable[Any]]


class EditRefused(Exception):
    """The edit is refused; nothing was changed. ``status`` is the HTTP answer."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


# ===================================================================== audit


def course_audit_sink(app_state: Any) -> AuditAppend | None:
    sink = getattr(app_state, COURSE_AUDIT_STATE_ATTR, None)
    if sink is None:
        sink = getattr(app_state, FALLBACK_AUDIT_STATE_ATTR, None)
    return sink


async def audit_course_edit(
    app_state: Any, action: str, *, actor_id: str, slug: str, details: Mapping[str, Any]
) -> bool:
    """Write one course-edit entry; True when it was recorded.

    ``details`` must hold ids, field names and counts only (no titles or free text: the
    Audit_Log refuses e-mail addresses and floats, and must not copy course content).
    """
    sink = course_audit_sink(app_state)
    if sink is None:
        logger.debug("no course audit sink configured; %s on %s not audited", action, slug)
        return False
    entry = AuditEntry(
        action=action,
        outcome="success",
        actor_id=actor_id,
        target_id=slug if len(slug) <= _AUDIT_ID_MAX else None,
        details={"slug": slug, **dict(details)},
    )
    try:
        await sink(entry)
    except Exception as exc:  # noqa: BLE001 - the edit is already written; record the failure loudly
        logger.error("course edit %s on %s by %s could not be audited (%s)", action, slug, actor_id,
                     type(exc).__name__)
        return False
    return True


# ================================================================= ownership


def planned_slug(state: Mapping[str, Any]) -> str | None:
    """The course a run planned or built (``spec`` / ``execute`` ``course_slug``)."""
    for phase in ("execute", "spec"):
        section = state.get(phase)
        if isinstance(section, Mapping) and isinstance(section.get("course_slug"), str):
            return str(section["course_slug"])
    return None


def _owner(run: GenerationRun) -> str | None:
    owner = run.params.get("owner_id") if isinstance(run.params, Mapping) else None
    return owner if isinstance(owner, str) and owner else None


@dataclass(frozen=True)
class CourseRuns:
    """The runs of one course: who owns it, which run an edit continues from, what is still running."""

    owners: frozenset[str]
    base: tuple[GenerationRun, dict[str, Any]] | None
    active: tuple[GenerationRun, ...]

    def may_edit(self, user_id: str, *, is_admin: bool) -> bool:
        return is_admin or user_id in self.owners

    @property
    def metered(self) -> bool:
        return self.base is not None and is_metered_params(self.base[0].params)


def course_runs(state_manager: Any, slug: str) -> CourseRuns:
    """Scan the checkpoint store for the runs of ``slug`` (sync; call from a thread)."""
    owners: set[str] = set()
    planned: list[tuple[GenerationRun, dict[str, Any]]] = []
    active: list[GenerationRun] = []
    for rid in state_manager.list_run_ids():
        loaded = state_manager.load(rid)
        if loaded is None:
            continue
        run, state = loaded
        if planned_slug(state) != slug:
            continue
        owner = _owner(run)
        if owner is not None:
            owners.add(owner)
        if run.status in ACTIVE_RUN_STATUSES:
            active.append(run)
        spec = state.get("spec")
        if isinstance(spec, Mapping) and spec.get("placeholder") is False:
            planned.append((run, state))
    base = max(planned, key=lambda item: item[0].updated_at, default=None)
    return CourseRuns(owners=frozenset(owners), base=base, active=tuple(active))


def require_editable(runs: CourseRuns) -> tuple[GenerationRun, dict[str, Any]]:
    """The run an edit continues from, or :class:`EditRefused` (409) when an edit cannot start now."""
    if runs.active:
        raise EditRefused(409, f"run {runs.active[0].id} for this course is still {runs.active[0].status}; "
                               "wait for it to finish before editing")
    if runs.base is None:
        raise EditRefused(409, "this course has no generation run to continue from (generate it from the studio first)")
    if runs.metered:
        # Program_Builder (Custom_Course) runs are billed in Credits through MeterGate. An edit run
        # would need its own Credits reservation, which the Program_Builder flow does not offer yet,
        # so it is refused rather than run unmetered.
        raise EditRefused(409, "this is a Custom_Course billed in Credits; edits are not available for it yet")
    return runs.base


# ================================================================= edit runs


def build_edit_run(
    base: GenerationRun,
    base_state: Mapping[str, Any],
    *,
    kind: str,
    requested_by: str,
    lesson_ids: Sequence[str] | None = None,
    voice_profile_id: str | None = None,
    force_scripts: bool = False,
    extra: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> tuple[GenerationRun, dict[str, Any], list[str]]:
    """``(run, state, completed)`` of a new queued run continuing ``base`` at EXECUTE (see module docstring)."""
    from ddi_ai.orchestrator.agent import PHASE_ORDER

    now = now or utc_now()
    start = PHASE_ORDER.index(EDIT_RESUME_PHASE)
    later = set(PHASE_ORDER[start:])
    state = {k: copy.deepcopy(v) for k, v in base_state.items() if k not in later}
    completed = list(PHASE_ORDER[:start])

    params: dict[str, Any] = {k: copy.deepcopy(v) for k, v in base.params.items() if k not in _DROPPED_PARAMS}
    if lesson_ids:
        params["lesson_ids"] = [str(lid) for lid in lesson_ids]
    if voice_profile_id is not None:
        params["voice_profile_id"] = voice_profile_id
    if force_scripts:
        params["force_scripts"] = True
    params[EDIT_PARAM] = {
        "kind": kind, "requested_by": requested_by, "base_run_id": str(base.id), **dict(extra or {}),
    }
    # A plan-only source would stop right after SPEC; an edit must build the changed parts.
    mode: RunMode = "review" if base.mode == "review" else "auto"
    # The edit continues the base run, so it keeps the base run's Render_Branding_Snapshot (Req 27.8).
    run = GenerationRun(
        id=uuid4(), course_id=base.course_id, program_name=base.program_name, mode=mode, phase="spec",
        status="queued", params=params, cost_cap_usd=base.cost_cap_usd,
        render_branding_snapshot=copy.deepcopy(base.render_branding_snapshot),
        created_at=now, updated_at=now,
    )
    run.log(
        f"course edit queued ({kind}); continues run {base.id} from {EDIT_RESUME_PHASE}",
        requested_by=requested_by, base_run_id=str(base.id), edit=kind,
        lesson_ids=[str(x) for x in lesson_ids] if lesson_ids else None,
    )
    return run, state, completed


def run_links(run_id: UUID | str) -> dict[str, str]:
    rid = str(run_id)
    return {"run_id": rid, "status": "queued", "status_url": f"/api/runs/{rid}", "events_url": f"/api/runs/{rid}/events"}


# ================================================================ estimates


def script_key(slug: str, lesson_id: str) -> str:
    return f"courses/{slug}/scripts/{lesson_id}.json"


def _script(storage: FileStorage, slug: str, lesson_id: str) -> Mapping[str, Any] | None:
    key = script_key(slug, lesson_id)
    if not storage.exists(key):
        return None
    try:
        doc = json.loads(storage.read_bytes(key))
    except (ValueError, UnicodeDecodeError):
        logger.warning("ignoring unreadable %s", key)
        return None
    return doc if isinstance(doc, Mapping) else None


def narration_characters(doc: Mapping[str, Any]) -> int:
    return sum(
        len(str(s.get("narration") or "")) for s in doc.get("sections") or [] if isinstance(s, Mapping)
    )


@dataclass(frozen=True)
class NarrationSize:
    characters: int
    scripted: tuple[str, ...]
    unscripted: tuple[str, ...]


def narration_size(storage: FileStorage, slug: str, course: Course) -> NarrationSize:
    """Characters the narration of every stored lesson script would send to the provider."""
    chars = 0
    scripted: list[str] = []
    unscripted: list[str] = []
    for lesson in course.lessons:
        doc = _script(storage, slug, lesson.id)
        if doc is None:
            unscripted.append(lesson.id)
            continue
        scripted.append(lesson.id)
        chars += narration_characters(doc)
    return NarrationSize(characters=chars, scripted=tuple(scripted), unscripted=tuple(unscripted))


def narration_usd(config: Any, provider: str, characters: int) -> Decimal | None:
    """USD for ``characters`` when ``voice.stock_voice.usd_per_1k_chars`` prices ``provider``; else None."""
    sv = config.voice.stock_voice
    rate = sv.usd_per_1k_chars
    if rate is None or sv.provider != provider:
        return None
    return (Decimal(characters) * Decimal(str(rate)) / Decimal(1000)).quantize(Decimal("0.0001"))


def talk_only_check(storage: FileStorage, slug: str, config: Any) -> dict[str, Any]:
    """C6: hands-on scripts written under an older demo policy (they need a rewrite to record demos)."""
    try:
        from ddi_ai.visuals import rerender as rr

        target = float(config.video.demo_ratio_target)
        ids = rr.stale_hands_on_ids(storage, slug, target)
        if not ids:
            return {"checked": True, "lesson_ids": []}
        est = rr.estimate_force_scripts(
            storage, [slug], demo_target=target, price=rr.config_price_fn(config), hands_on_only=True
        )
        return {
            "checked": True,
            "lesson_ids": list(ids),
            "llm_usd": str(est.llm_usd.quantize(Decimal("0.0001"))),
            "elevenlabs_credits": int(est.elevenlabs_credits),
            "confirmation_phrase": rr.confirmation_phrase([slug]),
            "declined_reason": "talk-only hands-on lesson; script rewrite declined",
        }
    except Exception as exc:  # noqa: BLE001 - advisory: the QA demo-presence gate still blocks those lessons
        logger.warning("talk-only hands-on check skipped for %s (%s)", slug, type(exc).__name__)
        return {"checked": False, "lesson_ids": []}


def estimate_key(slug: str, estimate_id: UUID | str) -> str:
    # Outside courses/: never listed in the asset index nor served by /api/courses/{slug}/files.
    return f"edits/courses/{slug}/{UUID(str(estimate_id))}.json"


def save_estimate(storage: FileStorage, slug: str, estimate: Mapping[str, Any]) -> None:
    storage.save(estimate_key(slug, estimate["estimate_id"]), json.dumps(dict(estimate), indent=2).encode("utf-8"))


def load_estimate(storage: FileStorage, slug: str, estimate_id: UUID | str, *, now: datetime | None = None
                  ) -> dict[str, Any] | None:  # fmt: skip
    """The stored estimate, or None when unknown, unreadable or expired."""
    key = estimate_key(slug, estimate_id)
    if not storage.exists(key):
        return None
    try:
        data = json.loads(storage.read_bytes(key))
        expires = datetime.fromisoformat(str(data["expires_at"]))
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or expires <= (now or utc_now()):
        return None
    return data


def drop_estimate(storage: FileStorage, slug: str, estimate_id: UUID | str) -> None:
    try:
        storage.delete(estimate_key(slug, estimate_id))
    except Exception:  # noqa: BLE001 - single use is best effort; it expires anyway
        logger.warning("could not delete course edit estimate %s", estimate_id)


def narrator_summary(doc: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """JSON-safe view of ``narration/narrator.json`` (strings and ints only, for the API and the audit)."""
    if not isinstance(doc, Mapping):
        return None
    out: dict[str, Any] = {}
    for key in ("kind", "voice_profile_id", "name", "provider", "voice_id", "label"):
        value = doc.get(key)
        if isinstance(value, str) and value:
            out[key] = value
    version = doc.get("version")
    if isinstance(version, int) and not isinstance(version, bool):
        out["version"] = version
    return out or None


# ============================================================ add content


@dataclass(frozen=True)
class LessonSpec:
    title: str
    summary: str | None
    type: str
    duration_minutes: int
    learning_outcome_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class SectionSpec:
    title: str
    summary: str | None = None
    project_title: str | None = None
    project_brief: str | None = None


def _lesson(lesson_id: str, spec: LessonSpec) -> Lesson:
    from ddi_ai.curriculum.engine import PRACTICAL_TYPES

    return Lesson(
        id=lesson_id, title=spec.title, type=spec.type, practical=spec.type in PRACTICAL_TYPES,  # type: ignore[arg-type]
        duration_minutes=spec.duration_minutes, summary=spec.summary or None,
        learning_outcome_ids=list(spec.learning_outcome_ids),
    )


def add_lessons(
    raw: Mapping[str, Any],
    lessons: Sequence[LessonSpec],
    *,
    section_number: int | None = None,
    new_section: SectionSpec | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], list[str], int]:
    """``course.json`` with ``lessons`` appended to a section; ``(document, new lesson ids, section number)``.

    Exactly one of ``section_number`` (an existing content section) and ``new_section`` (a new
    section inserted before the capstone, which moves one season down) is given. Raises
    :class:`EditRefused` (422) for an unknown or full section, a new section outside 4-8
    lessons or past the season limit; ``pydantic.ValidationError`` when the result would not be
    a valid ``Course`` (e.g. unknown learning outcome ids).
    """
    if (section_number is None) == (new_section is None):
        raise EditRefused(422, "give either section_id or new_section")
    if not lessons:
        raise EditRefused(422, "add at least one lesson")
    Course.model_validate(dict(raw))  # the stored document must be valid before it is edited
    seasons = [dict(s) for s in raw.get("seasons") or []]
    doc: dict[str, Any] = dict(raw)
    if section_number is not None:
        if not 1 <= section_number <= len(seasons):
            raise EditRefused(422, f"unknown section {section_number}; this course has sections 1-{len(seasons)}")
        season = seasons[section_number - 1]
        existing = list(season.get("lessons") or [])
        if len(existing) + len(lessons) > MAX_LESSONS_PER_SEASON:
            raise EditRefused(
                422,
                f"section {section_number} has {len(existing)} lessons and holds at most {MAX_LESSONS_PER_SEASON}; "
                "add the lesson to another section or create a new section",
            )
        ids = [Lesson.make_id(section_number, len(existing) + i) for i in range(1, len(lessons) + 1)]
        added = [_lesson(lid, spec).model_dump(mode="json") for lid, spec in zip(ids, lessons, strict=True)]
        seasons[section_number - 1] = {**season, "lessons": [*existing, *added]}
        number = section_number
    else:
        assert new_section is not None
        number = len(seasons) + 1
        if number > MAX_TOTAL_SEASONS - 1:
            raise EditRefused(422, f"this course already has the maximum of {MAX_TOTAL_SEASONS - 1} content sections")
        if not MIN_LESSONS_PER_SEASON <= len(lessons) <= MAX_LESSONS_PER_SEASON:
            raise EditRefused(
                422, f"a new section needs {MIN_LESSONS_PER_SEASON}-{MAX_LESSONS_PER_SEASON} lessons, got {len(lessons)}"
            )
        ids = [Lesson.make_id(number, i) for i in range(1, len(lessons) + 1)]
        title = new_section.title
        season_obj = Season(
            number=number, title=title, summary=new_section.summary or None,
            lessons=[_lesson(lid, spec) for lid, spec in zip(ids, lessons, strict=True)],
            quiz=Quiz(title=f"{title} quiz"),
            project=Project(
                title=new_section.project_title or f"{title} project",
                brief=new_section.project_brief or new_section.summary or f"Apply what you learned in {title}.",
            ),
        )
        seasons.append(season_obj.model_dump(mode="json"))
        capstone = dict(doc.get("capstone") or {})
        capstone["season_number"] = number + 1  # the capstone stays the final season
        doc["capstone"] = capstone
    doc["seasons"] = seasons
    doc["updated_at"] = (now or utc_now()).isoformat()
    Course.model_validate(doc)  # never write a course.json the pipeline cannot read
    return doc, ids, number


AUTHOR_ADDITIONS_PREFIX = "Also cover: "


def extend_lesson(raw: Mapping[str, Any], lesson_id: str, instructions: str, *, now: datetime | None = None
                  ) -> dict[str, Any]:  # fmt: skip
    """``course.json`` with ``instructions`` appended to the lesson's summary.

    The summary is part of the lesson fingerprint the Scriptwriter checks, so the next run
    limited to this lesson writes a new script that covers the addition (then narration,
    video and QA for that lesson only).
    """
    doc: dict[str, Any] = dict(raw)
    seasons = [dict(s) for s in doc.get("seasons") or []]
    for si, season in enumerate(seasons):
        lessons = [dict(x) for x in season.get("lessons") or []]
        for li, lesson in enumerate(lessons):
            if lesson.get("id") != lesson_id:
                continue
            old = str(lesson.get("summary") or "").strip()
            addition = f"{AUTHOR_ADDITIONS_PREFIX}{instructions.strip()}"
            lessons[li] = {**lesson, "summary": f"{old}\n\n{addition}" if old else addition}
            seasons[si] = {**season, "lessons": lessons}
            doc["seasons"] = seasons
            doc["updated_at"] = (now or utc_now()).isoformat()
            Course.model_validate(doc)
            return doc
    raise EditRefused(404, f"lesson {lesson_id} not found in this course")


def keep_script_revision(storage: FileStorage, slug: str, lesson_id: str) -> str | None:
    """Copy the lesson's current script (JSON and Markdown) to ``script_revisions/``; the JSON key, or None."""
    from ddi_ai.orchestrator.phases import script_revision_key

    key = script_key(slug, lesson_id)
    if not storage.exists(key):
        return None
    raw = storage.read_bytes(key)
    try:
        doc = json.loads(raw)
        revision = int(doc.get("revision") or 0) if isinstance(doc, dict) else 0
    except (ValueError, TypeError, UnicodeDecodeError):
        revision = 0
    while storage.exists(script_revision_key(slug, lesson_id, revision)):
        revision += 1  # an earlier edit already kept this revision
    backup = script_revision_key(slug, lesson_id, revision)
    storage.save(backup, raw)
    md_key = f"courses/{slug}/scripts/{lesson_id}.md"
    if storage.exists(md_key):
        storage.save(script_revision_key(slug, lesson_id, revision, "md"), storage.read_bytes(md_key))
    return backup


def estimate_expiry(now: datetime | None = None) -> datetime:
    return (now or utc_now()) + ESTIMATE_TTL


__all__ = [
    "ACTION_CONTENT_ADDED",
    "ACTION_COURSE_EDITED",
    "ACTION_VOICE_CHANGED",
    "COURSE_AUDIT_STATE_ATTR",
    "CourseRuns",
    "EditRefused",
    "LessonSpec",
    "NarrationSize",
    "SectionSpec",
    "add_lessons",
    "audit_course_edit",
    "build_edit_run",
    "course_runs",
    "drop_estimate",
    "estimate_expiry",
    "estimate_key",
    "extend_lesson",
    "keep_script_revision",
    "load_estimate",
    "narration_size",
    "narration_usd",
    "narrator_summary",
    "require_editable",
    "run_links",
    "save_estimate",
    "talk_only_check",
]
