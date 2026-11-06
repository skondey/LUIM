"""QA Critic sub-agent: the VERIFY phase (task 24.4; Req 2.9, 5.12).

Runs every quality gate over ``courses/<slug>/`` and writes
``courses/<slug>/qa/report.json`` + ``report.md``:

* **coverage** (:mod:`ddi_ai.qa.coverage`): every lesson has script / narration /
  video, every season its quiz and project, outcomes are assessed.
* **accuracy** (:mod:`ddi_ai.qa.accuracy`): deterministic checks, plus the LLM
  review against the cited research when an LLM client is given.
* **accessibility** (:mod:`ddi_ai.qa.accessibility`): captions, contrast, widgets.
* **voice_fidelity**: ``narration/quality_report.json`` (``passed``,
  ``lessons[].needs_review``). Missing report: a minor "skipped" finding when
  no narration was produced, a minor note (gate passes) when every lesson was
  narrated with a premade stock voice (nothing to compare against), a major
  finding otherwise.
* **pacing** / **duration** (:mod:`ddi_ai.qa.pacing`): Speaking_Rate and
  not-measurable warnings, slide dwell failures and the pace-adjusted duration
  gate from each lesson's ``qa/<id>.pacing.json``. Only reported once some
  lesson has pacing QA data. A target above the maximum lesson length adds a
  ``pacing_overrun:<id>`` review item.
* **visual** (:mod:`ddi_ai.visuals.gate`): the Visual_Gate (Req 32.1-32.4,
  32.13) from each lesson's ``qa/<id>.timeline.json``, ``qa/<id>.visual_plan.json``
  and frame-diff results (``qa/<id>.framecheck.json``, or the injected
  ``frame_checker``). Only reported once some lesson has visual QA data.
* **demo_presence** (:func:`ddi_ai.visuals.demo_share.demo_presence_gate`): a
  rendered Hands_On_Lesson with demoable content and no real recorded
  ``screen_capture`` segment (or every Demoable_Beat fell back) is a blocker
  naming the lesson, its demoable beats/steps, the demos shown and the fallback
  reasons. Concept and physical-skill lessons are exempt; a lesson with at least
  one real demo passes (the Demo_Share warning still applies). Only reported when
  some rendered lesson is subject to it.
* **review**: items that need a human sign-off: the research topic map's
  ``review_required`` / ``physical_skill`` flags, demo shot lists with
  ``review_required``, lessons whose narration ``needs_review`` and pacing
  overruns. An item is
  cleared by an entry in ``courses/<slug>/qa/approvals.json``::

      {"approved": [{"item": "demo:s01e02", "by": "jane", "at": "2025-01-01T00:00:00Z"}]}

``publish_allowed`` is ``true`` only when no finding is a blocker, every gate
passed and every review item is approved. The Publisher (task 26) refuses to
publish otherwise. A gate that crashes is recorded as a failed gate with a
blocker finding, never skipped silently.

CLI::

    python -m ddi_ai.agents.qa_critic --slug docker [--no-llm]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Awaitable, Callable, Collection, Sequence
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from ddi_ai.llm.errors import BudgetExceededError, LLMAccountError
from ddi_ai.models.base import utc_now
from ddi_ai.qa.findings import Finding, GateResult
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger("ddi_ai.agents.qa_critic")

# "pacing" / "duration" appear only when the course has pacing QA data (ddi_ai.qa.pacing);
# "visual" only when it has visual QA data (ddi_ai.visuals.gate).
# "demo_presence" only when some rendered lesson is a Hands_On_Lesson with demoable content.
GATE_ORDER: tuple[str, ...] = (
    "coverage", "accuracy", "accessibility", "voice_fidelity", "pacing", "duration", "visual",
    "demo_presence", "review",
)  # fmt: skip
VOICE_GATE = "voice_fidelity"
VISUAL_GATE = "visual"
DEMO_PRESENCE_GATE = "demo_presence"
REVIEW_GATE = "review"


def qa_prefix(slug: str) -> str:
    return f"courses/{slug}/qa"


def report_keys(slug: str) -> tuple[str, str]:
    """``(report.json, report.md)`` storage keys."""
    return f"{qa_prefix(slug)}/report.json", f"{qa_prefix(slug)}/report.md"


def approvals_key(slug: str) -> str:
    return f"{qa_prefix(slug)}/approvals.json"


class ReviewItem(BaseModel):
    item: str  # e.g. "research:topic_map", "physical_skill", "demo:s01e02", "narration:s01e03"
    reason: str
    approved: bool = False
    approved_by: str | None = None
    approved_at: str | None = None


class QAReport(BaseModel):
    slug: str
    created_at: datetime = Field(default_factory=utc_now)
    llm_review: bool = False
    gates: list[GateResult] = Field(default_factory=list)
    review_items: list[ReviewItem] = Field(default_factory=list)
    publish_allowed: bool = False
    blocking_reasons: list[str] = Field(default_factory=list)
    # Set by the orchestrator's VERIFY phase after an auto-revision round (None: not attempted).
    auto_revise: dict[str, Any] | None = None
    # "partial run: N of M lessons" when only some lessons were made (``--lessons``); never publishable.
    partial_run: str | None = None
    # Per-lesson pacing rows (ddi_ai.qa.pacing.LessonPacing.to_dict): profile, target, measured,
    # deviation, duration gate result, mm:ss (Req 3.5). Recomputed on every run / re-render (Req 3.7).
    pacing: list[dict[str, Any]] = Field(default_factory=list)
    # Per-lesson Visual_Gate rows (ddi_ai.visuals.gate.VisualGateResult.to_dict): beats, beats on
    # screen, Visual_Coverage, longest Static_Interval, label mismatches, failing beats (Req 32.1, 32.3).
    visuals: list[dict[str, Any]] = Field(default_factory=list)

    def gate(self, name: str) -> GateResult | None:
        return next((g for g in self.gates if g.gate == name), None)

    def to_json(self) -> str:
        return self.model_dump_json(indent=2)


# ------------------------------------------------------------------ helpers


def _json_or_none(storage: FileStorage, key: str) -> Any:
    try:
        return json.loads(storage.read_bytes(key).decode("utf-8"))
    except (OSError, ValueError, KeyError, FileNotFoundError):
        return None


def load_approvals(storage: FileStorage, slug: str) -> dict[str, dict[str, Any]]:
    """``item -> approval entry`` from ``qa/approvals.json`` (missing or malformed file = none)."""
    key = approvals_key(slug)
    if not storage.exists(key):
        return {}
    data = _json_or_none(storage, key)
    entries = data.get("approved") if isinstance(data, dict) else None
    out: dict[str, dict[str, Any]] = {}
    for entry in entries or []:
        if isinstance(entry, dict) and isinstance(entry.get("item"), str) and entry["item"].strip():
            out[entry["item"].strip()] = entry
    return out


def narration_produced(storage: FileStorage, slug: str) -> bool:
    return any(k.endswith(".wav") for k in storage.list(f"courses/{slug}/narration"))


def stock_narrator(storage: FileStorage, slug: str) -> dict[str, Any] | None:
    """The stock voice descriptor when every narrated lesson used a premade stock voice, else None.

    Reads the per-lesson ``narration/<id>.timing.json`` files (``voice.kind``);
    a course with any cloned-voice (or unlabelled) lesson is not "stock".
    """
    prefix = f"courses/{slug}/narration"
    keys = storage.list(prefix)
    wavs = [k for k in keys if k.endswith(".wav")]
    if not wavs:
        return None
    voice: dict[str, Any] | None = None
    for wav in wavs:
        timing = _json_or_none(storage, wav[: -len(".wav")] + ".timing.json")
        v = timing.get("voice") if isinstance(timing, dict) else None
        if not isinstance(v, dict) or v.get("kind") != "stock":
            return None
        voice = voice or v
    return voice


# -------------------------------------------------------------- voice gate


def check_voice_fidelity(
    storage: FileStorage, slug: str, *, narration_expected: bool | None = None
) -> tuple[GateResult, list[ReviewItem]]:
    """Gate from ``narration/quality_report.json`` plus a review item per ``needs_review`` lesson."""
    key = f"courses/{slug}/narration/quality_report.json"
    if narration_expected is None:
        narration_expected = narration_produced(storage, slug)
    findings: list[Finding] = []
    items: list[ReviewItem] = []
    if not storage.exists(key):
        stock = stock_narrator(storage, slug)
        if stock is not None:
            # A premade stock voice has no reference recording of a person to compare against.
            findings.append(Finding(
                gate=VOICE_GATE, severity="minor", item=f"courses/{slug}/narration",
                message=(f"narrated with stock synthetic voice {stock.get('label') or stock.get('voice_id')} "
                         f"({stock.get('provider')}); no fidelity comparison against a reference sample"),
            ))
            return GateResult.from_findings(VOICE_GATE, findings), items
        if narration_expected:
            findings.append(Finding(gate=VOICE_GATE, severity="major", item=key,
                                    message="narration exists but has no voice quality report"))
        else:
            findings.append(Finding(gate=VOICE_GATE, severity="minor", item=key,
                                    message="gate skipped: no narration was produced"))
        return GateResult.from_findings(VOICE_GATE, findings), items
    data = _json_or_none(storage, key)
    if not isinstance(data, dict):
        findings.append(Finding(gate=VOICE_GATE, severity="major", item=key, message="not a JSON object"))
        return GateResult.from_findings(VOICE_GATE, findings), items
    for lesson in data.get("lessons") or []:
        if not isinstance(lesson, dict) or not lesson.get("needs_review"):
            continue
        lid = str(lesson.get("lesson_id") or lesson.get("id") or "?")
        metrics = lesson.get("metrics") if isinstance(lesson.get("metrics"), dict) else {}
        failures = lesson.get("failures") or metrics.get("failures")
        detail = "; ".join(str(f) for f in failures) if isinstance(failures, list) and failures else ""
        reason = detail or "narration flagged for review by the voice quality check"
        findings.append(Finding(gate=VOICE_GATE, severity="minor", item=lid, message=f"needs review: {reason}"))
        items.append(ReviewItem(item=f"narration:{lid}", reason=reason))
    # Flagged lessons are cleared through approvals (review gate); a failed report
    # with nothing flagged cannot be approved per lesson, so it fails this gate.
    if data.get("passed") is not True and not items:
        findings.append(Finding(gate=VOICE_GATE, severity="major", item=key,
                                message="voice quality report did not pass"))
    return GateResult.from_findings(VOICE_GATE, findings), items


# ------------------------------------------------------- demo presence


def check_demo_presence(
    storage: FileStorage, slug: str, *, lesson_ids: Collection[str] | None = None
) -> GateResult | None:
    """Demo-presence gate over every rendered lesson (bugfix 2.26); None when no lesson is subject to it.

    Per lesson with a ``videos/<id>.edl.json``: the course lesson, its script, its Visual_Plan
    (``qa/<id>.visual_plan.json``) and its install sandbox spec, through
    :func:`ddi_ai.visuals.demo_share.demo_presence_gate`. A talk-only Hands_On_Lesson is a blocker
    naming the lesson; install steps no sandbox can record are listed as minor findings.
    """
    from ddi_ai.agents.sandbox_builder import install_spec_key
    from ddi_ai.qa.coverage import load_course
    from ddi_ai.visuals.demo_share import NOT_RECORDED_LABEL, demo_presence_gate

    try:
        course = load_course(storage, slug)
    except Exception:  # noqa: BLE001 - the coverage gate reports an unreadable course
        return None
    selected = set(lesson_ids) if lesson_ids is not None else None
    findings: list[Finding] = []
    applied = 0
    for lesson in course.lessons:
        if selected is not None and lesson.id not in selected:
            continue
        edl = _json_or_none(storage, f"courses/{slug}/videos/{lesson.id}.edl.json")
        if not isinstance(edl, dict):
            continue  # not rendered: the coverage gate reports the missing video
        script = _json_or_none(storage, f"courses/{slug}/scripts/{lesson.id}.json")
        plan = _json_or_none(storage, f"courses/{slug}/qa/{lesson.id}.visual_plan.json")
        install = _json_or_none(storage, install_spec_key(slug, lesson.id))
        result = demo_presence_gate(
            edl, plan if isinstance(plan, dict) else None, lesson,
            script=script if isinstance(script, dict) else None,
            install=install if isinstance(install, dict) else None,
        )  # fmt: skip
        if result is None:
            continue
        applied += 1
        findings.append(Finding(gate=DEMO_PRESENCE_GATE, severity="minor" if result.passed else "blocker",
                                item=lesson.id, message=result.reason))  # fmt: skip
        for step in result.not_recorded:
            findings.append(Finding(gate=DEMO_PRESENCE_GATE, severity="minor", item=lesson.id,
                                    message=f"{NOT_RECORDED_LABEL}: {step} (shown on a slide)"))  # fmt: skip
    if not applied:
        return None
    return GateResult.from_findings(DEMO_PRESENCE_GATE, findings)


# ------------------------------------------------------------- review flags


def collect_review_items(storage: FileStorage, slug: str) -> tuple[list[ReviewItem], list[Finding]]:
    """Review items from the research topic map and the demo shot lists."""
    items: list[ReviewItem] = []
    notes: list[Finding] = []
    try:
        from ddi_ai.agents.scriptwriter import LexicalResearchRetriever

        topic_map = LexicalResearchRetriever.from_storage(storage, slug)[1]
    except Exception as exc:  # noqa: BLE001 - no research is not fatal for QA
        notes.append(Finding(gate=REVIEW_GATE, severity="minor", item=f"research/{slug}",
                             message=f"research topic map unavailable ({type(exc).__name__}); flags not checked"))
    else:
        if topic_map.review_required:
            items.append(ReviewItem(item="research:topic_map",
                                    reason=topic_map.review_reason or "the subject requires expert review"))
        if topic_map.physical_skill:
            notes_text = "; ".join(topic_map.safety_notes) if topic_map.safety_notes else "no safety notes"
            items.append(ReviewItem(item="physical_skill",
                                    reason=f"physical skill course: safety content needs review ({notes_text})"))
    for key in storage.list(f"courses/{slug}/demos"):
        if not key.endswith("/shotlist.json"):
            continue
        data = _json_or_none(storage, key)
        if not isinstance(data, dict):
            notes.append(Finding(gate=REVIEW_GATE, severity="major", item=key, message="unreadable shot list"))
            continue
        if data.get("review_required"):
            lid = key.rsplit("/", 2)[-2]
            reasons = [str(r) for r in data.get("review_reasons") or []]
            items.append(ReviewItem(item=f"demo:{lid}", reason="; ".join(reasons) or "demo flagged for review"))
    return items, notes


def apply_approvals(items: Sequence[ReviewItem], approvals: dict[str, dict[str, Any]]) -> list[ReviewItem]:
    out = []
    for it in items:
        entry = approvals.get(it.item)
        if entry is None:
            out.append(it)
        else:
            out.append(it.model_copy(update={
                "approved": True,
                "approved_by": str(entry.get("by")) if entry.get("by") is not None else None,
                "approved_at": str(entry.get("at")) if entry.get("at") is not None else None,
            }))
    return out


def review_gate(items: Sequence[ReviewItem], notes: Sequence[Finding]) -> GateResult:
    findings = list(notes)
    for it in items:
        if it.approved:
            findings.append(Finding(gate=REVIEW_GATE, severity="minor", item=it.item,
                                    message=f"approved by {it.approved_by or '?'}: {it.reason}"))
        else:
            findings.append(Finding(gate=REVIEW_GATE, severity="major", item=it.item,
                                    message=f"human review required: {it.reason}"))
    return GateResult.from_findings(REVIEW_GATE, findings)


# ------------------------------------------------------------------ agent


def _crashed(gate: str, exc: BaseException) -> GateResult:
    return GateResult(gate=gate, passed=False, findings=[
        Finding(gate=gate, severity="blocker", item=gate, message=f"gate crashed: {type(exc).__name__}: {exc}")
    ])


def budget_blocked_message(gate: str, exc: BudgetExceededError) -> str:
    """Actionable text for a gate whose LLM calls were blocked by the run's cost cap."""
    return (
        f"{gate} review stopped: run cost cap reached "
        f"(${exc.spent_usd:.2f} of ${exc.ceiling_usd:.2f}); resume with --cost-cap <higher>"
    )


def _budget_blocked(gate: str, exc: BudgetExceededError) -> GateResult:
    message = budget_blocked_message(gate, exc)
    # On the orchestrator logger so the console shows it next to the run's phase logs.
    logging.getLogger("ddi_ai.orchestrator").error("QA gate %s: %s", gate, message)
    return GateResult(gate=gate, passed=False, findings=[
        Finding(gate=gate, severity="blocker", item=gate, message=message)
    ])


class QACritic:
    """Runs the quality gates and writes the QA report."""

    name = "qa_critic"

    def __init__(
        self,
        storage: FileStorage,
        *,
        llm: Any = None,
        retriever: Any = None,
        brand_kit: Any = None,
        require_narration: bool = True,
        require_video: bool = True,
        narration_expected: bool | None = None,
        force_review: bool = False,
        lesson_ids: Collection[str] | None = None,
        max_lesson_minutes: float | None = None,
        frame_checker: Callable[..., Any] | None = None,
    ) -> None:
        from ddi_ai.qa.pacing import DEFAULT_MAX_LESSON_MINUTES, validate_max_lesson_minutes

        self.storage = storage
        # Maximum lesson length for the pacing overrun review flag (Req 3.4; 5..60 min).
        self.max_lesson_minutes = validate_max_lesson_minutes(
            DEFAULT_MAX_LESSON_MINUTES if max_lesson_minutes is None else max_lesson_minutes
        )
        # Partial run (``--lessons``): coverage checks only these lessons; the report never publishes.
        self.lesson_ids = list(lesson_ids) if lesson_ids is not None else None
        self.llm = llm
        # True: ignore qa/accuracy_cache/ and re-review every lesson with the LLM.
        self.force_review = force_review
        # {"total": lessons reviewed, "reused": served from the cache} of the last run().
        self.accuracy_stats: dict[str, int] = {}
        # TODO(rag): inject the RAG retriever (ddi_ai.rag) when rag.enabled; accuracy
        # falls back to LexicalResearchRetriever.from_storage when this is None.
        self.retriever = retriever
        self.brand_kit = brand_kit
        self.require_narration = require_narration
        self.require_video = require_video
        self.narration_expected = narration_expected
        # (slug, lesson_id, events) -> frame-diff results, used when a lesson has no stored
        # qa/<id>.framecheck.json (ddi_ai.visuals.framecheck.ffmpeg_frame_checker; Req 32.4).
        self.frame_checker = frame_checker

    def _kit(self) -> Any:
        if self.brand_kit is not None:
            return self.brand_kit
        try:
            from ddi_ai.brand.kit import load_brand_kit

            return load_brand_kit()
        except Exception as exc:  # noqa: BLE001 - contrast checks on themes are skipped
            logger.warning("brand kit unavailable for the accessibility gate: %s", exc)
            return None

    async def _gate(self, name: str, fn: Callable[[], Awaitable[GateResult] | GateResult]) -> GateResult:
        try:
            result = fn()
            if asyncio.iscoroutine(result):
                result = await result
            return result  # type: ignore[return-value]
        except LLMAccountError:
            raise  # no credit / bad key: fail the run, do not record a crashed gate
        except BudgetExceededError as exc:  # recorded as a failed gate, with a way out
            return _budget_blocked(name, exc)
        except Exception as exc:  # noqa: BLE001 - recorded as a failed gate
            logger.error("QA gate %s crashed: %s", name, exc)
            return _crashed(name, exc)

    async def run(self, slug: str, *, write: bool = True) -> QAReport:
        from ddi_ai.qa.accessibility import check_accessibility
        from ddi_ai.qa.accuracy import check_accuracy_async
        from ddi_ai.qa.coverage import check_coverage

        s = self.storage
        self.accuracy_stats = {}
        gates = [
            await self._gate("coverage", lambda: check_coverage(
                s, slug, require_narration=self.require_narration, require_video=self.require_video,
                lesson_ids=self.lesson_ids)),
            await self._gate("accuracy", lambda: check_accuracy_async(
                s, slug, llm=self.llm, retriever=self.retriever, force=self.force_review,
                stats=self.accuracy_stats)),
            await self._gate("accessibility", lambda: check_accessibility(s, slug, brand_kit=self._kit())),
        ]
        voice_items: list[ReviewItem] = []
        try:
            voice, voice_items = check_voice_fidelity(s, slug, narration_expected=self.narration_expected)
        except Exception as exc:  # noqa: BLE001
            voice = _crashed(VOICE_GATE, exc)
        gates.append(voice)
        pacing_rows: list[dict[str, Any]] = []
        pacing_items: list[ReviewItem] = []
        try:
            from ddi_ai.qa.pacing import check_pacing

            pacing = check_pacing(s, slug, lesson_ids=self.lesson_ids, max_length_min=self.max_lesson_minutes)
            if pacing.present:  # no pacing QA data at all: gates not reported
                gates.extend(pacing.gates())
                pacing_rows = pacing.rows()
                pacing_items = [ReviewItem(item=lp.review_item, reason=lp.review_reason) for lp in pacing.overruns()]
        except Exception as exc:  # noqa: BLE001 - recorded as a failed gate; other gates keep running
            logger.error("QA gate pacing crashed: %s", exc)
            gates.append(_crashed("pacing", exc))
        visual_rows: list[dict[str, Any]] = []
        try:
            from ddi_ai.visuals.gate import check_visuals

            visual = check_visuals(s, slug, lesson_ids=self.lesson_ids, frame_checker=self.frame_checker)
            if visual.present:  # no visual QA data at all: gate not reported
                gates.append(visual.gate())
                visual_rows = visual.rows()
        except Exception as exc:  # noqa: BLE001 - recorded as a failed gate; other gates keep running
            logger.error("QA gate %s crashed: %s", VISUAL_GATE, exc)
            gates.append(_crashed(VISUAL_GATE, exc))
        try:
            presence = check_demo_presence(s, slug, lesson_ids=self.lesson_ids)
            if presence is not None:  # no Hands_On_Lesson with demoable content: gate not reported
                gates.append(presence)
        except Exception as exc:  # noqa: BLE001 - recorded as a failed gate; other gates keep running
            logger.error("QA gate %s crashed: %s", DEMO_PRESENCE_GATE, exc)
            gates.append(_crashed(DEMO_PRESENCE_GATE, exc))
        try:
            flagged, notes = collect_review_items(s, slug)
            items = apply_approvals([*flagged, *voice_items, *pacing_items], load_approvals(s, slug))
            gates.append(review_gate(items, notes))
        except Exception as exc:  # noqa: BLE001
            items = []
            gates.append(_crashed(REVIEW_GATE, exc))

        report = QAReport(slug=slug, llm_review=self.llm is not None, gates=gates, review_items=items,
                          pacing=pacing_rows, visuals=visual_rows)
        report.blocking_reasons = blocking_reasons(report)
        report.publish_allowed = not report.blocking_reasons
        if self.lesson_ids is not None:
            mark_partial(report, *partial_counts(s, slug, self.lesson_ids))
        if write:
            write_report(s, report)
        return report


def partial_counts(storage: FileStorage, slug: str, lesson_ids: Collection[str]) -> tuple[int, int]:
    """``(selected lessons in the course, all lessons)``; ``(len(lesson_ids), 0)`` without a readable course."""
    from ddi_ai.qa.coverage import load_course

    try:
        course = load_course(storage, slug)
    except Exception:  # noqa: BLE001 - the coverage gate reports the unreadable course
        return len(set(lesson_ids)), 0
    all_ids = [lesson.id for season in course.seasons for lesson in season.lessons]
    return len(set(lesson_ids) & set(all_ids)), len(all_ids)


def mark_partial(report: QAReport, selected: int, total: int) -> QAReport:
    """Flag a partial run (``--lessons``): ``partial run: N of M lessons``, never publishable."""
    line = f"partial run: {selected} of {total} lessons"
    report.partial_run = line
    reason = f"{line} (a partial course is never published)"
    if reason not in report.blocking_reasons:
        report.blocking_reasons.append(reason)
    report.publish_allowed = False
    return report


def blocking_reasons(report: QAReport) -> list[str]:
    reasons = []
    for g in report.gates:
        blockers = g.by_severity("blocker")
        if blockers:
            reasons.append(f"{g.gate}: {len(blockers)} blocker finding(s)")
        if not g.passed:
            reasons.append(f"{g.gate}: gate failed")
    pending = [it.item for it in report.review_items if not it.approved]
    if pending:
        reasons.append(f"unapproved review item(s): {', '.join(pending)}")
    return reasons


def auto_revise_line(summary: dict[str, Any]) -> str:
    """``Auto-revision: revised N shots in M lessons ($X); K accuracy findings remain`` (+ skip reason)."""
    line = (
        f"Auto-revision: revised {int(summary.get('shot_count') or 0)} shots in "
        f"{int(summary.get('lesson_count') or 0)} lessons (${summary.get('cost_usd') or '0'}); "
        f"{int(summary.get('accuracy_findings_remaining') or 0)} accuracy findings remain"
    )
    if summary.get("reason"):
        line += f" ({summary['reason']})"
    return line


def render_markdown(report: QAReport) -> str:
    lines = [
        f"# QA report: {report.slug}",
        "",
        f"Generated {report.created_at.isoformat()} (LLM accuracy review: {'yes' if report.llm_review else 'no'}).",
        "",
        f"**Publish allowed: {'yes' if report.publish_allowed else 'no'}**",
        "",
    ]
    if report.partial_run:
        lines += [f"**{report.partial_run}**: only the selected lessons were checked; never published.", ""]
    if report.blocking_reasons:
        lines += ["## Blocking", "", *(f"- {r}" for r in report.blocking_reasons), ""]
    if report.auto_revise:
        lines += ["## Auto-revision", "", auto_revise_line(report.auto_revise), ""]
    lines += ["## Gates", "", "| Gate | Result | Blocker | Major | Minor |", "|---|---|---|---|---|"]
    for g in report.gates:
        lines.append(
            f"| {g.gate} | {'pass' if g.passed else 'FAIL'} | {len(g.by_severity('blocker'))} | "
            f"{len(g.by_severity('major'))} | {len(g.by_severity('minor'))} |"
        )
    lines.append("")
    if report.pacing:
        lines += [
            "## Lesson pacing",
            "",
            "| Lesson | Pace_Profile | Target | Measured | Deviation | Duration gate | Human review |",
            "|---|---|---|---|---|---|---|",
        ]
        for row in report.pacing:
            dev = row.get("deviation_pct")
            overrun = row.get("overrun_min")
            lines.append(
                f"| {row.get('lesson_id')} | {row.get('profile') or '-'} | {row.get('target') or '-'} | "
                f"{row.get('measured') or '-'} | {f'{dev:+.1f}%' if isinstance(dev, (int, float)) else '-'} | "
                f"{row.get('result')} | {f'overrun {overrun:.1f} min' if isinstance(overrun, (int, float)) else '-'} |"
            )
        lines.append("")
    if report.visuals:
        lines += [
            "## Lesson visuals",
            "",
            "| Lesson | Beats | On screen | Visual_Coverage | Longest Static_Interval | Label mismatches | Visual_Gate |",
            "|---|---|---|---|---|---|---|",
        ]
        for row in report.visuals:
            cov = row.get("visual_coverage_pct")
            longest = row.get("longest_static_interval_s")
            lines.append(
                f"| {row.get('lesson_id')} | {row.get('beats')} | {row.get('beats_on_screen')} | "
                f"{f'{cov:.1f}%' if isinstance(cov, (int, float)) else '-'} | "
                f"{f'{longest:.1f} s' if isinstance(longest, (int, float)) else '-'} | "
                f"{row.get('label_mismatches')} | {row.get('result')} |"
            )
        lines.append("")
        failing = [(row.get("lesson_id"), f) for row in report.visuals for f in row.get("failing_beats") or []]
        if failing:
            lines += ["| Lesson | Beat | Span | Condition | Reason |", "|---|---|---|---|---|"]
            for lid, f in failing:
                lines.append(
                    f"| {lid} | {f.get('beat_id') or '-'} | {f.get('start')}-{f.get('end')} | "
                    f"{f.get('condition')} | {f.get('reason')} |"
                )
            lines.append("")
    if report.review_items:
        lines += ["## Human review", ""]
        for it in report.review_items:
            state = f"approved by {it.approved_by or '?'}" if it.approved else "PENDING"
            lines.append(f"- `{it.item}` ({state}): {it.reason}")
        lines += ["", f"Approve items in `{approvals_key(report.slug)}`.", ""]
    for g in report.gates:
        if not g.findings:
            continue
        lines += [f"## {g.gate}", ""]
        for f in g.findings:
            lines.append(f"- **{f.severity}** `{f.item}`: {f.message}")
        lines.append("")
    lines += [
        "Automated accessibility checks do not replace manual testing with assistive "
        "technologies and an expert accessibility review.",
        "",
    ]
    return "\n".join(lines)


def write_report(storage: FileStorage, report: QAReport) -> tuple[str, str]:
    json_key, md_key = report_keys(report.slug)
    k1 = storage.save(json_key, (report.to_json() + "\n").encode("utf-8"))
    k2 = storage.save(md_key, render_markdown(report).encode("utf-8"))
    return k1, k2


# --------------------------------------------------------------------- CLI


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the QA gates on a course and write qa/report.json.")
    parser.add_argument("--slug", required=True, help="course slug (courses/<slug>/)")
    parser.add_argument("--no-llm", action="store_true", help="skip the LLM accuracy review")
    parser.add_argument("--no-require-narration", action="store_true")
    parser.add_argument("--no-require-video", action="store_true")
    parser.add_argument("--profile", choices=["dev", "test", "prod"], default=None)
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    from ddi_ai.storage.files import get_storage

    llm = None
    if not args.no_llm:
        try:
            from ddi_ai.config.loader import load_config
            from ddi_ai.llm.client import LLMClient

            llm = LLMClient(load_config(args.profile))
        except Exception as exc:  # noqa: BLE001 - deterministic checks still run
            print(f"warning: LLM unavailable ({exc}); running without the LLM review", file=sys.stderr)
    critic = QACritic(get_storage(), llm=llm, require_narration=not args.no_require_narration,
                      require_video=not args.no_require_video)
    try:
        report = asyncio.run(critic.run(args.slug))
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for g in report.gates:
        print(f"{g.gate:15} {'pass' if g.passed else 'FAIL'} ({len(g.findings)} finding(s))")
    print(f"publish_allowed: {str(report.publish_allowed).lower()}")
    for r in report.blocking_reasons:
        print(f"  - {r}")
    print(f"report: {report_keys(args.slug)[0]}")
    return 0 if report.publish_allowed else 3


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "GATE_ORDER",
    "QACritic",
    "QAReport",
    "ReviewItem",
    "apply_approvals",
    "approvals_key",
    "auto_revise_line",
    "blocking_reasons",
    "mark_partial",
    "partial_counts",
    "DEMO_PRESENCE_GATE",
    "check_demo_presence",
    "check_voice_fidelity",
    "stock_narrator",
    "collect_review_items",
    "load_approvals",
    "render_markdown",
    "report_keys",
    "write_report",
]
