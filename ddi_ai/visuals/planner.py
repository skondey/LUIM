"""Visual_Planner (task 18.4; Req 29.2, 29.3, 29.13, 30.3-30.7, 31.1, 31.2, 31.10, 31.17, 32.8, 32.11).

One LLM call per lesson maps every Explanation_Beat to one Visual. The reply
is JSON validated against :class:`VisualPlanDraft`; everything after that is
deterministic post-processing that turns the draft into the stored
:class:`VisualPlan`:

1. **Classification (Req 30.3).** Each beat keeps the LLM's ``demoable`` flag
   and a reason cut to exactly one sentence of at most 200 characters
   (:func:`one_sentence`).
2. **Demo matching (Req 30.4, 30.6).** A demoable beat is shown as a demo only
   when a recorded segment's command has the same normalised tokens
   (:func:`command_tokens`) as the command the beat narrates, and that segment
   succeeded (:attr:`RecordedDemo.failure` is ``None``). Otherwise the beat
   falls back to its diagram and a :class:`DemoFallback` names the command and
   the failure type. No command or output is ever invented: a demo Visual only
   references a recorded segment.
3. **Diagram_Specs (Req 31.1, 31.2).** Consecutive diagram beats with the same
   ``visual_id`` share one Visual; its spec (the last one given in the run) is
   parsed and validated against the beats it spans with
   :func:`~ddi_ai.visuals.spec.validate.parse_and_validate`, then stored in
   canonical printed form under the planner's visual id.
4. **Differs rule (Req 29.3).** :func:`differs` must hold between every beat
   and the previous one.
5. **Regenerate once.** Beats with an invalid or missing spec, a broken differs
   rule or no plan entry are sent back to the LLM once, with the errors fed
   back. Whatever is still wrong afterwards is a per-beat :class:`PlanFailure`
   (Req 29.13, 31.2) for the Visual_Gate.
6. **Labels (Req 31.10).** Every diagram label is checked with
   :func:`~ddi_ai.visuals.labels.check_labels` against the narration of the
   beats the Visual spans, the research facts, the recorded demo commands and
   output, and the Brand_Kit facts. Mismatches are recorded (they fail the
   Visual_Gate later).
7. **Descriptions (Req 31.17).** A diagram's description must have 1-3
   sentences and name every category. A draft that does not is replaced by
   :func:`describe`, built from the diagram model.

Caching (Req 32.8): the plan is keyed by the beat narration, research fact
ids and content hashes, the Brand_Kit sha256, :data:`PLANNER_PROMPT_VERSION`,
the visuals config, the demo inventory and the LLM route, through
:mod:`ddi_ai.cache.reuse`. A plan with no failures is remembered; an
unchanged lesson then reuses it with no LLM call (``cache == "reused"``).
Cost (Req 32.11): ``cost_usd`` is the sum of this lesson's planner calls; the
shared :class:`~ddi_ai.llm.usage.UsageTracker` records every call of the run.

:meth:`VisualPlan.to_timeline` converts the plan into the
:class:`~ddi_ai.visuals.timeline.TimelinePlan` the scheduler takes. Beats
with a recorded failure and no Visual are left out of it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import shlex
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ddi_ai.agents.base import SubAgent
from ddi_ai.cache.reuse import fingerprint, remember, reusable_outputs, route_model
from ddi_ai.llm.client import LLMClient
from ddi_ai.llm.errors import BudgetExceededError, LLMAccountError, LLMConfigError, LLMError
from ddi_ai.prompts import render_prompt
from ddi_ai.storage.files import FileStorage
from ddi_ai.video_pipeline.captions import split_sentences
from ddi_ai.visuals.beats import Beat
from ddi_ai.visuals.labels import check_labels, diagram_labels, normalise
from ddi_ai.visuals.spec.model import VISUAL_TYPES, DiagramModel, DiagramSpecError, equivalent, is_ident
from ddi_ai.visuals.spec.parser import parse
from ddi_ai.visuals.spec.printer import print_spec
from ddi_ai.visuals.spec.validate import parse_and_validate
from ddi_ai.visuals.timeline import DEMO_TYPE, PlannedBeat, PlannedVisual, TimelinePlan

logger = logging.getLogger(__name__)

#: Bump when the prompt or the post-processing changes what a plan contains (cache key, Req 32.8).
PLANNER_PROMPT_VERSION = 1
CACHE_STAGE = "visual_plan"
MAX_REASON_CHARS = 200
MAX_DESCRIPTION_SENTENCES = 3
_OUTPUT_EXCERPT_CHARS = 400
#: Errors that stop the run (no credit / bad key, misconfiguration, cost ceiling) instead of failing beats.
_FATAL = (LLMAccountError, LLMConfigError, BudgetExceededError)
_FACT_CHARS = 500

DemoFailure = Literal["outcome_mismatch", "timeout", "recording_failure"]

#: Final failure reason per problem code (recorded in the lesson's QA data, Req 29.13).
FAILURE_REASONS: dict[str, str] = {
    "missing_from_plan": "missing_from_plan",
    "no_visual": "no_visual",
    "spec_invalid": "spec_invalid_after_regeneration",
    "not_different": "not_different_from_previous",
    "llm_error": "planner_llm_error",
}


# ================================================================ inputs


@dataclass(frozen=True)
class ResearchFact:
    """A research fact from the RAG_Store used for this lesson."""

    id: str
    text: str


@dataclass(frozen=True)
class RecordedDemo:
    """A demo segment recorded in the sandbox during this lesson's generation run.

    ``command`` is the terminal command line or the browser action. The outcome
    checks of Req 30.6 come from the recording: ``expect_success`` (a non-zero
    exit status is a mismatch), ``expected_output`` (must appear in ``output``)
    and, for browser segments, ``reached`` (the planned page or element).
    """

    segment_id: str
    command: str
    kind: Literal["terminal", "browser"] = "terminal"
    exit_status: int | None = 0
    output: str = ""
    duration_s: float = 0.0
    start_s: float = 0.0
    timed_out: bool = False
    expect_success: bool = True
    expected_output: str | None = None
    reached: bool = True

    @property
    def failure(self) -> DemoFailure | None:
        """Why this segment cannot be shown (Req 30.6), or ``None`` if it is usable."""
        if not math.isfinite(self.duration_s) or self.duration_s <= 0:
            return "recording_failure"
        if self.timed_out:
            return "timeout"
        if self.kind == "terminal" and self.expect_success and self.exit_status != 0:
            return "outcome_mismatch"
        if self.kind == "browser" and not self.reached:
            return "outcome_mismatch"
        if self.expected_output and self.expected_output not in self.output:
            return "outcome_mismatch"
        return None

    def inventory(self) -> dict[str, Any]:
        """The prompt view of the segment (design: recorded demo inventory)."""
        return {
            "segment_id": self.segment_id,
            "kind": self.kind,
            "command": self.command,
            "exit_status": self.exit_status,
            "output_excerpt": self.output[:_OUTPUT_EXCERPT_CHARS],
            "duration": round(self.duration_s, 3),
            "usable": self.failure is None,
        }


# ================================================================ LLM schema


class BeatDraft(BaseModel):
    """The LLM's entry for one beat."""

    model_config = ConfigDict(extra="ignore")

    beat_id: str
    demoable: bool = False
    reason: str = ""
    command: str | None = None
    segment_id: str | None = None
    visual_id: str | None = None
    spec: str | None = None
    description: str | None = None


class VisualPlanDraft(BaseModel):
    """What the LLM returns for a lesson (or, on regeneration, for the rejected beats)."""

    model_config = ConfigDict(extra="ignore")

    beats: list[BeatDraft] = Field(default_factory=list)


# ================================================================ stored plan


class DemoRef(BaseModel):
    segment_id: str
    start_s: float
    end_s: float


class PlanVisual(BaseModel):
    visual_id: str
    type: str  # a Diagram_Spec Visual type, or "demo"
    spec: str | None = None
    demo_ref: DemoRef | None = None


class PlanBeat(BaseModel):
    beat_id: str
    sentences: list[int]
    demoable: bool
    reason: str
    visual: PlanVisual | None = None
    description: str | None = None


class PlanFailure(BaseModel):
    beat_id: str
    reason: str
    detail: str = ""


class DemoFallback(BaseModel):
    beat_id: str
    command: str
    failure: DemoFailure
    segment_id: str | None = None


class LabelMismatchRecord(BaseModel):
    label: str
    visual_id: str
    beat_id: str | None = None
    timestamp: str | None = None


class VisualPlan(BaseModel):
    """A lesson's Visual_Plan as stored in its QA data (``<lesson>.visual_plan.json``)."""

    lesson_id: str
    planner_prompt_version: int = PLANNER_PROMPT_VERSION
    cache_key: str = ""
    cache: Literal["reused", "new"] = "new"
    cost_usd: float = 0.0
    llm_calls: int = 0
    beats: list[PlanBeat] = Field(default_factory=list)
    failures: list[PlanFailure] = Field(default_factory=list)
    demo_fallbacks: list[DemoFallback] = Field(default_factory=list)
    label_mismatches: list[LabelMismatchRecord] = Field(default_factory=list)

    def to_timeline(self, beats: Sequence[Beat]) -> TimelinePlan:
        """The scheduling view (:class:`TimelinePlan`); beats without a Visual are left out."""
        by_id = {b.id: b for b in beats}
        planned: list[PlannedBeat] = []
        visuals: dict[str, PlannedVisual] = {}
        for pb in self.beats:
            if pb.visual is None or pb.beat_id not in by_id:
                continue
            vid = pb.visual.visual_id
            planned.append(PlannedBeat.from_beat(by_id[pb.beat_id], vid))
            if vid in visuals:
                continue
            if pb.visual.type == DEMO_TYPE:
                visuals[vid] = PlannedVisual.demo(vid)
            else:
                visuals[vid] = PlannedVisual.from_model(parse(pb.visual.spec or ""))
        return TimelinePlan(beats=tuple(planned), visuals=tuple(visuals.values()))


# ================================================================ pure helpers

_PROMPT_PREFIX = re.compile(r"^\s*(?:\$|#|>|PS>)\s+")
_ENDS_SENTENCE = re.compile(r"[.!?\u2026][\"'\u201d\u2019)\]]*$")
# A stop that ``split_sentences`` would treat as a sentence end: one followed, after any run of
# further stops and closing quotes/brackets, by whitespace or the end of the text.
_INLINE_STOP = re.compile(r"[.!?\u2026](?=[.!?\u2026\"'\u201d\u2019)\]]*(?:\s|$))")


def command_tokens(command: str | None) -> tuple[str, ...]:
    """Normalised tokens of a command line: NFKC, shell prompt and backticks dropped, shell split, case-folded."""
    text = unicodedata.normalize("NFKC", command or "").strip().strip("`").strip()
    text = _PROMPT_PREFIX.sub("", text)
    try:
        parts = shlex.split(text)
    except ValueError:
        parts = text.split()
    return tuple(p.casefold() for p in parts if p)


def match_demo(
    command: str | None, segment_id: str | None, demos: Sequence[RecordedDemo]
) -> tuple[RecordedDemo | None, DemoFailure | None]:
    """The usable recorded segment performing ``command``, else ``(None, failure type)``.

    Candidates are segments whose command tokens equal ``command``'s. A usable
    candidate wins, preferring ``segment_id``. With candidates but none usable,
    the failure is the preferred (or first) candidate's. With no candidate the
    recording is missing (``recording_failure``).
    """
    tokens = command_tokens(command)
    candidates = [d for d in demos if tokens and command_tokens(d.command) == tokens]
    usable = [d for d in candidates if d.failure is None]
    if usable:
        return next((d for d in usable if d.segment_id == segment_id), usable[0]), None
    if candidates:
        chosen = next((d for d in candidates if d.segment_id == segment_id), candidates[0])
        return None, chosen.failure
    return None, "recording_failure"


def one_sentence(text: str | None, limit: int = MAX_REASON_CHARS) -> str:
    """The first sentence of ``text``, cut at a word boundary to at most ``limit`` characters ("" if none)."""
    sentences = split_sentences(text or "")
    if not sentences:
        return ""
    s = sentences[0]
    if len(s) <= limit and _ENDS_SENTENCE.search(s):
        return s
    body = s.rstrip(".!?\u2026 ")
    if len(body) > limit - 1:
        body = body[: limit - 1]
        if " " in body:
            body = body[: body.rfind(" ")]
        body = body.rstrip(" ,;:-")
    return body + "."


def _default_reason(demoable: bool, command: str | None) -> str:
    if demoable and command:
        return one_sentence(f"The beat narrates running {' '.join(command.split())}.")
    if demoable:
        return "The beat narrates a hands-on step."
    return "The beat explains an idea that is shown as a diagram."


def description_ok(text: str | None, model: DiagramModel) -> bool:
    """1-3 sentences naming every category of ``model`` (case, punctuation and spacing ignored)."""
    sentences = split_sentences(text or "")
    if not 1 <= len(sentences) <= MAX_DESCRIPTION_SENTENCES:
        return False
    hay = normalise(text or "")
    return all(normalise(c.label) in hay for c in model.categories)


_TYPE_WORDS = {
    "architecture": "architecture diagram",
    "flow": "flow diagram",
    "sequence": "sequence diagram",
    "layers": "layer diagram",
    "comparison": "comparison",
    "timeline": "timeline",
    "before_after": "before-and-after view",
    "icon_composition": "icon composition",
    "code_highlight": "code highlight",
    "comparison_table": "comparison table",
}
_ARROW_WORDS = {"->": "leads to", "<-": "comes from", "<->": "works both ways with", "--": "is linked to"}


def _inline(text: str) -> str:
    """``text`` without sentence-ending punctuation, so it cannot add a sentence.

    Every stop that :func:`split_sentences` would end a sentence at (including one before a closing
    bracket or quote, as in ``"(e.g.) app"``) is dropped. What is left ends in no stop-and-closer run,
    so placing the text before a space, comma, bracket or the template's own full stop adds no
    boundary either. Only punctuation and spacing change, so ``normalise`` of the label is kept.
    """
    return " ".join(_INLINE_STOP.sub("", text).split())


def _join(items: Sequence[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def describe(model: DiagramModel) -> str:
    """A 1-2 sentence description naming every category and each connection's relationship (Req 31.17)."""
    what = _TYPE_WORDS.get(model.visual_type, "diagram")
    labels = {e.id: _inline(e.label) for e in model.elements}
    parts: list[str] = []
    for c in model.categories:
        members = [labels[e.id] for e in model.elements if e.category == c.id]
        name = _inline(c.label)
        parts.append(f"{name} ({', '.join(members)})" if members else name)
    if parts:
        first = f"This {what} shows {_join(parts)}."
    elif model.code_blocks:
        first = f"This {what} shows code from the lesson."
    else:
        first = f"This {what} shows {_inline(model.title or 'the idea of this beat')}."
    sentences = [first]
    rels = [
        f"{labels.get(c.src, _inline(c.src))} "
        f"{_inline(c.label) if c.label else _ARROW_WORDS.get(c.arrow, 'connects to')} "
        f"{labels.get(c.dst, _inline(c.dst))}"
        for c in model.connections
    ]
    if rels:
        sentences.append(f"The connections show that {_join(rels)}.")
    return " ".join(sentences)


@dataclass(frozen=True)
class BeatVisual:
    """What a beat shows, for :func:`differs`."""

    beat_id: str
    visual_id: str
    visual_type: str
    model: DiagramModel | None = None
    demo: tuple[str, float, float] | None = None  # (segment_id, start_s, end_s)


def differs(prev: BeatVisual, cur: BeatVisual) -> bool:
    """Req 29.3: ``cur`` differs from ``prev`` (type, spec or demo reference, or a new Build_Step in ``cur``'s beat)."""
    if prev.visual_type != cur.visual_type:
        return True
    if cur.visual_type == DEMO_TYPE:
        return prev.demo != cur.demo
    if prev.model is None or cur.model is None:
        return True
    if not equivalent(prev.model, cur.model):
        return True
    return any(step.beat_id == cur.beat_id for step in cur.model.steps)


# ================================================================ resolution


@dataclass
class _Item:
    beat: Beat
    demoable: bool = False
    reason: str = ""
    visual: BeatVisual | None = None
    spec: str | None = None  # canonical printed spec (diagram Visuals)
    problems: list[tuple[str, str]] = field(default_factory=list)  # (code, message)
    run: tuple[int, int] | None = None  # diagram run (first, last) index


@dataclass
class _Pass:
    items: list[_Item]
    fallbacks: list[DemoFallback]

    def problems(self) -> dict[str, list[tuple[str, str]]]:
        return {it.beat.id: it.problems for it in self.items if it.problems}


def _unique(vid: str, used: set[str]) -> str:
    if vid not in used:
        return vid
    k = 2
    while f"{vid}-{k}" in used:
        k += 1
    return f"{vid}-{k}"


def _resolve(
    beats: Sequence[Beat],
    drafts: Mapping[str, BeatDraft],
    demos: Sequence[RecordedDemo],
    validate_options: Mapping[str, Any],
) -> _Pass:
    items = [_Item(beat=b) for b in beats]
    fallbacks: list[DemoFallback] = []
    kinds: list[str | None] = []
    vids: list[str] = []
    segments: list[RecordedDemo | None] = []

    # 1. Classification and demo matching.
    for i, (beat, item) in enumerate(zip(beats, items)):
        d = drafts.get(beat.id)
        vids.append(d.visual_id if d is not None and is_ident(d.visual_id) else f"v{i + 1}")
        segments.append(None)
        if d is None:
            item.reason = _default_reason(False, None)
            item.problems.append(("missing_from_plan", f"beat {beat.id} has no entry in the plan"))
            kinds.append(None)
            continue
        item.demoable = bool(d.demoable)
        item.reason = one_sentence(d.reason) or _default_reason(item.demoable, d.command)
        if item.demoable:
            seg, failure = match_demo(d.command, d.segment_id, demos)
            if seg is not None:
                segments[i] = seg
                kinds.append(DEMO_TYPE)
                continue
            command = " ".join((d.command or "").split()) or "(no command narrated)"
            fallbacks.append(
                DemoFallback(beat_id=beat.id, command=command, failure=failure or "recording_failure",
                             segment_id=d.segment_id)  # fmt: skip
            )
        kinds.append("diagram")

    # 2. Visuals: demo segments, and runs of diagram beats sharing a visual id.
    used: set[str] = set()
    i = 0
    while i < len(beats):
        kind = kinds[i]
        if kind is None:
            i += 1
            continue
        if kind == DEMO_TYPE:
            seg = segments[i]
            assert seg is not None
            prev = items[i - 1].visual if i > 0 else None
            ref = (seg.segment_id, round(seg.start_s, 3), round(seg.start_s + seg.duration_s, 3))
            if prev is not None and prev.visual_type == DEMO_TYPE and prev.visual_id == vids[i] and prev.demo == ref:
                vid = prev.visual_id  # same segment again: one Visual (the differs rule rejects it)
            else:
                vid = _unique(vids[i], used)
                used.add(vid)
            items[i].visual = BeatVisual(beats[i].id, vid, DEMO_TYPE, demo=ref)
            i += 1
            continue
        j = i
        while j + 1 < len(beats) and kinds[j + 1] == "diagram" and vids[j + 1] == vids[i]:
            j += 1
        run_beats = list(beats[i : j + 1])
        texts = [drafts[b.id].spec for b in run_beats if b.id in drafts and (drafts[b.id].spec or "").strip()]
        run_items = items[i : j + 1]
        if not texts:
            for it in run_items:
                fb = next((f for f in fallbacks if f.beat_id == it.beat.id), None)
                why = (
                    f"the narrated demo `{fb.command}` cannot be shown ({fb.failure}); give a diagram spec instead"
                    if fb is not None
                    else "no Diagram_Spec was given"
                )
                it.problems.append(("no_visual", f"beat {it.beat.id}: {why}"))
        else:
            try:
                model = parse_and_validate(texts[-1], run_beats, **validate_options)
            except DiagramSpecError as exc:
                for it in run_items:
                    it.problems.append(("spec_invalid", f"beat {it.beat.id}: Visual {vids[i]}: {exc}"))
            else:
                vid = _unique(vids[i], used)
                used.add(vid)
                model = replace(model, visual_id=vid)
                text = print_spec(model)
                for it in run_items:
                    it.visual = BeatVisual(it.beat.id, vid, model.visual_type, model=model)
                    it.spec = text
                    it.run = (i, j)
        i = j + 1

    # 3. Differs rule (Req 29.3).
    for prev, cur in zip(items, items[1:]):
        if prev.visual is not None and cur.visual is not None and not differs(prev.visual, cur.visual):
            cur.problems.append(
                (
                    "not_different",
                    f"beat {cur.beat.id} shows the same Visual as beat {prev.beat.id} with no new Build_Step "
                    f"anchored to a word of beat {cur.beat.id}",
                )
            )
    return _Pass(items, fallbacks)


# ================================================================ planner


class VisualPlanner(SubAgent):
    """LLM Visual_Planner (see module docstring)."""

    name = "visual_planner"
    role = "visual_planner"

    def __init__(
        self,
        llm: LLMClient,
        storage: FileStorage | None = None,
        *,
        brand_kit_sha256: str = "",
        brand_facts: Sequence[str] = (),
        visuals_config: Any = None,
        validate_options: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(llm, prompt_version=f"v{PLANNER_PROMPT_VERSION}")
        self.storage = storage
        self.brand_kit_sha256 = brand_kit_sha256
        self.brand_facts = tuple(brand_facts)
        self.visuals_config = visuals_config
        self.validate_options = dict(validate_options or {})

    # ------------------------------------------------------------ prompts

    def new_conversation(self) -> list[dict[str, Any]]:
        system = render_prompt(self.system_prompt, visual_types=", ".join(VISUAL_TYPES))
        return [{"role": "system", "content": system}]

    def _plan_messages(
        self, lesson_id: str, beats: Sequence[Beat], facts: Sequence[ResearchFact], demos: Sequence[RecordedDemo]
    ) -> list[dict[str, Any]]:
        def dump(value: Any) -> str:
            return json.dumps(value, ensure_ascii=False, indent=1)

        content = self.prompt(
            "plan",
            lesson_id=lesson_id,
            beats_json=dump([{"beat_id": b.id, "narration": b.text, "words": len(b.text.split())} for b in beats]),
            facts_json=dump([{"id": f.id, "text": f.text[:_FACT_CHARS]} for f in facts]),
            demos_json=dump([d.inventory() for d in demos]),
            brand_json=dump(list(self.brand_facts)),
        )
        return [*self.new_conversation(), {"role": "user", "content": content}]

    # ------------------------------------------------------------ caching

    def cache_key(
        self,
        lesson_id: str,
        beats: Sequence[Beat],
        facts: Sequence[ResearchFact] = (),
        demos: Sequence[RecordedDemo] = (),
    ) -> str:
        """Visual_Plan cache key (Req 32.8; the demo inventory and LLM route are included too)."""
        return fingerprint(
            CACHE_STAGE,
            {
                "lesson_id": lesson_id,
                "beats": [[b.id, list(b.sentences), b.text] for b in beats],
                "facts": [[f.id, hashlib.sha256(f.text.encode("utf-8")).hexdigest()] for f in facts],
                "brand_kit": self.brand_kit_sha256,
                "brand_facts": list(self.brand_facts),
                "prompt_version": PLANNER_PROMPT_VERSION,
                "visuals": self.visuals_config,
                "demos": [asdict(d) for d in demos],
                "model": route_model(self.llm, self.role),
            },
        )

    @staticmethod
    def plan_key(slug: str, lesson_id: str) -> str:
        return f"courses/{slug}/qa/{lesson_id}.visual_plan.json"

    def _cached(self, slug: str, lesson_id: str, key: str) -> VisualPlan | None:
        outputs = reusable_outputs(self.storage, slug, CACHE_STAGE, lesson_id, key)
        if not outputs or self.storage is None:
            return None
        try:
            plan = VisualPlan.model_validate_json(self.storage.read_bytes(outputs[0]))
        except (OSError, ValueError):
            return None  # unreadable cache entry: treated as absent (Req 32.8)
        if plan.cache_key != key or plan.failures:
            return None
        return plan.model_copy(update={"cache": "reused", "cost_usd": 0.0, "llm_calls": 0})

    # ------------------------------------------------------------ planning

    async def plan(
        self,
        *,
        slug: str,
        lesson_id: str,
        beats: Sequence[Beat],
        facts: Sequence[ResearchFact] = (),
        demos: Sequence[RecordedDemo] = (),
        force: bool = False,
    ) -> VisualPlan:
        """Plan (or reuse) the Visual_Plan of one lesson and save it with the lesson's QA data."""
        beats = list(beats)
        key = self.cache_key(lesson_id, beats, facts, demos)
        if not force:
            cached = self._cached(slug, lesson_id, key)
            if cached is not None:
                return cached

        cost = 0.0
        calls = 0
        messages = self._plan_messages(lesson_id, beats, facts, demos)
        try:
            draft, response = await self.llm.complete_json(messages, VisualPlanDraft, self.role)
        except _FATAL:
            raise
        except LLMError as exc:
            logger.warning("visual plan for %s: LLM failed (%s)", lesson_id, type(exc).__name__)
            return self._save(slug, lesson_id, self._llm_failure(lesson_id, key, beats, exc, calls=1))
        cost += float(response.cost_usd)
        calls += 1

        drafts = self._by_beat(draft, beats)
        result = _resolve(beats, drafts, demos, self.validate_options)
        problems = result.problems()
        if problems:
            regen_messages = [
                *messages,
                {"role": "assistant", "content": draft.model_dump_json()},
                {"role": "user", "content": self._regenerate_prompt(problems)},
            ]
            try:
                fixed, response = await self.llm.complete_json(regen_messages, VisualPlanDraft, self.role)
            except _FATAL:
                raise
            except LLMError as exc:
                logger.warning("visual plan for %s: regeneration failed (%s)", lesson_id, type(exc).__name__)
                calls += 1
            else:
                cost += float(response.cost_usd)
                calls += 1
                merged = dict(drafts)
                for beat_id, d in self._by_beat(fixed, beats).items():
                    if beat_id in problems:
                        merged[beat_id] = d
                result = _resolve(beats, merged, demos, self.validate_options)
                drafts = merged

        plan = self._assemble(lesson_id, key, beats, drafts, result, facts, demos)
        plan.cost_usd = round(cost, 6)
        plan.llm_calls = calls
        return self._save(slug, lesson_id, plan)

    @staticmethod
    def _by_beat(draft: VisualPlanDraft, beats: Sequence[Beat]) -> dict[str, BeatDraft]:
        known = {b.id for b in beats}
        out: dict[str, BeatDraft] = {}
        for d in draft.beats:
            if d.beat_id in known and d.beat_id not in out:
                out[d.beat_id] = d
        return out

    def _regenerate_prompt(self, problems: Mapping[str, list[tuple[str, str]]]) -> str:
        lines = [f"- {message}" for issues in problems.values() for _, message in issues]
        return self.prompt("regenerate", problems="\n".join(lines), beat_ids=", ".join(problems))

    def _assemble(
        self,
        lesson_id: str,
        key: str,
        beats: Sequence[Beat],
        drafts: Mapping[str, BeatDraft],
        result: _Pass,
        facts: Sequence[ResearchFact],
        demos: Sequence[RecordedDemo],
    ) -> VisualPlan:
        shared = [f.text for f in facts] + [s for d in demos for s in (d.command, d.output)] + list(self.brand_facts)
        plan_beats: list[PlanBeat] = []
        failures: list[PlanFailure] = []
        mismatches: list[LabelMismatchRecord] = []
        checked: set[str] = set()
        items = result.items
        for it in items:
            visual: PlanVisual | None = None
            description: str | None = None
            v = it.visual
            if v is not None and v.visual_type == DEMO_TYPE and v.demo is not None:
                seg, start, end = v.demo
                visual = PlanVisual(visual_id=v.visual_id, type=DEMO_TYPE,
                                    demo_ref=DemoRef(segment_id=seg, start_s=start, end_s=end))  # fmt: skip
            elif v is not None and v.model is not None and it.run is not None:
                visual = PlanVisual(visual_id=v.visual_id, type=v.visual_type, spec=it.spec)
                first, last = it.run
                run_items = items[first : last + 1]
                own = drafts[it.beat.id].description if it.beat.id in drafts else None
                candidates = [own] + [drafts[r.beat.id].description for r in run_items if r.beat.id in drafts]
                description = next((c.strip() for c in candidates if c and description_ok(c, v.model)), None)
                description = description or describe(v.model)
                if v.visual_id not in checked:
                    checked.add(v.visual_id)
                    sources = [r.beat.text for r in run_items] + shared
                    for m in check_labels(v.visual_id, diagram_labels(v.model), sources):
                        mismatches.append(LabelMismatchRecord(**m.to_dict()))
            for code, message in it.problems:
                failures.append(PlanFailure(beat_id=it.beat.id, reason=FAILURE_REASONS[code], detail=message))
            plan_beats.append(
                PlanBeat(
                    beat_id=it.beat.id,
                    sentences=list(it.beat.sentences),
                    demoable=it.demoable,
                    reason=it.reason,
                    visual=visual,
                    description=description,
                )
            )
        return VisualPlan(
            lesson_id=lesson_id,
            cache_key=key,
            beats=plan_beats,
            failures=failures,
            demo_fallbacks=result.fallbacks,
            label_mismatches=mismatches,
        )

    @staticmethod
    def _llm_failure(lesson_id: str, key: str, beats: Sequence[Beat], exc: Exception, *, calls: int) -> VisualPlan:
        detail = f"the Visual_Planner LLM call failed ({type(exc).__name__})"
        return VisualPlan(
            lesson_id=lesson_id,
            cache_key=key,
            llm_calls=calls,
            beats=[
                PlanBeat(beat_id=b.id, sentences=list(b.sentences), demoable=False,
                         reason="The planner produced no Visual for this beat.")  # fmt: skip
                for b in beats
            ],
            failures=[PlanFailure(beat_id=b.id, reason=FAILURE_REASONS["llm_error"], detail=detail) for b in beats],
        )

    def _save(self, slug: str, lesson_id: str, plan: VisualPlan) -> VisualPlan:
        """Write the plan to the lesson's QA data; remember it for reuse only when it has no failures."""
        if self.storage is None or not slug:
            return plan
        out = self.plan_key(slug, lesson_id)
        self.storage.save(out, (plan.model_dump_json(indent=2) + "\n").encode("utf-8"))
        if not plan.failures:
            remember(self.storage, slug, CACHE_STAGE, lesson_id, plan.cache_key, [out])
        return plan


__all__ = [
    "CACHE_STAGE",
    "FAILURE_REASONS",
    "MAX_REASON_CHARS",
    "PLANNER_PROMPT_VERSION",
    "BeatDraft",
    "BeatVisual",
    "DemoFallback",
    "DemoRef",
    "LabelMismatchRecord",
    "PlanBeat",
    "PlanFailure",
    "PlanVisual",
    "RecordedDemo",
    "ResearchFact",
    "VisualPlan",
    "VisualPlanDraft",
    "VisualPlanner",
    "command_tokens",
    "describe",
    "description_ok",
    "differs",
    "match_demo",
    "one_sentence",
]
