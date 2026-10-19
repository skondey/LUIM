"""Technical accuracy gate (task 24.2; Req 2.9).

Deterministic checks over ``courses/<slug>/scripts/<lesson_id>.json``:

* **Demo commands.** For a ``screen_capture`` lesson every terminal command in
  the demo section samples must have been executed: it appears as a shot label
  in ``demos/<id>/shotlist.json`` or in the output of ``terminal.cast``.
  A command never executed is a *major* finding; a failed shot is a *blocker*.
* **Citations.** Every citation id used by a section exists in the script's
  ``citations`` list (*major* otherwise).
* **Brand claims.** Sentences that mention "Desert Diamond" together with a
  number, "founded", "located" or "award" are flagged *minor* for review
  (only brand-kit facts may be stated).

Optional LLM review (:class:`AccuracyReviewer`): narration is checked against
the cited research snippets for factual errors, unsupported claims, outdated
information and unsafe advice. A finding is kept only if its quote appears
verbatim in the script. Budget/config/account errors (no credit, bad key)
propagate; other LLM errors become one *major* "accuracy review unavailable"
finding per lesson (accuracy was not verified, so publishing is blocked).

Completed LLM reviews are cached per lesson in
``courses/<slug>/qa/accuracy_cache/<lesson_id>.json`` keyed by a fingerprint of
the script content, research snippets, prompt version and model, so a resumed
run (or the QA pass after auto-revision) only re-reviews changed lessons.
Failed reviews are never cached; ``force=True`` bypasses the cache.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, Field

from ddi_ai.agents.base import SubAgent
from ddi_ai.agents.demo_engineer import screen_capture_section
from ddi_ai.agents.scriptwriter import LexicalResearchRetriever, ResearchRetriever, ResearchSnippet
from ddi_ai.cache.reuse import fingerprint, reuse_line, route_model
from ddi_ai.llm.client import LLMClient
from ddi_ai.llm.errors import BudgetExceededError, LLMAccountError, LLMConfigError, LLMError
from ddi_ai.models.base import utc_now
from ddi_ai.qa.findings import Finding, GateResult
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

GATE = "accuracy"
ISSUE_KINDS = ("factual_error", "unsupported_claim", "outdated", "unsafe_advice")
ISSUE_SEVERITY = {
    "unsafe_advice": "blocker",
    "factual_error": "major",
    "outdated": "major",
    "unsupported_claim": "minor",
}
BRAND = "desert diamond"
_BRAND_CLAIM = re.compile(r"\d|\bfounded\b|\blocated\b|\baward", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_WS = re.compile(r"\s+")
MAX_SNIPPETS = 12
CACHE_DIR = "accuracy_cache"  # courses/<slug>/qa/accuracy_cache/<lesson_id>.json


def _norm(text: str) -> str:
    return _WS.sub(" ", text).strip()


# ================================================================ loading


def load_scripts(storage: FileStorage, slug: str) -> dict[str, dict[str, Any]]:
    """``lesson_id -> raw script document`` for every readable script JSON."""
    out: dict[str, dict[str, Any]] = {}
    for key in storage.list(f"courses/{slug}/scripts"):
        if not key.endswith(".json"):
            continue
        try:
            doc = json.loads(storage.read_bytes(key))
        except ValueError as exc:
            logger.warning("unreadable script %s: %s", key, exc)
            continue
        if isinstance(doc, dict):
            out[str(doc.get("lesson_id") or key.rsplit("/", 1)[1][:-5])] = doc
    return out


def _sections(script: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [s for s in script.get("sections") or [] if isinstance(s, Mapping)]


def _cast_output(raw: bytes) -> str:
    """Concatenated text of an asciicast v2 file (output and input events)."""
    parts: list[str] = []
    for line in raw.decode("utf-8", errors="replace").splitlines()[1:]:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, list) and len(event) >= 3 and isinstance(event[2], str):
            parts.append(event[2])
    return "".join(parts)


# ================================================================ deterministic checks


def check_demo_commands(storage: FileStorage, slug: str, lesson_id: str, script: Mapping[str, Any]) -> list[Finding]:
    findings: list[Finding] = []
    prefix = f"courses/{slug}/demos/{lesson_id}"
    shotlist: Mapping[str, Any] = {}
    if storage.exists(f"{prefix}/shotlist.json"):
        try:
            loaded = json.loads(storage.read_bytes(f"{prefix}/shotlist.json"))
            shotlist = loaded if isinstance(loaded, Mapping) else {}
        except ValueError:
            findings.append(Finding(gate=GATE, severity="major", item=lesson_id, message="shotlist.json is unreadable"))
    shots = [s for s in shotlist.get("shots") or [] if isinstance(s, Mapping)]
    for shot in shots:
        if shot.get("failed"):
            findings.append(Finding(
                gate=GATE, severity="blocker", item=f"{lesson_id}/{shot.get('id', '?')}",
                message=f"demo shot failed ({shot.get('status', 'failed')}): {shot.get('label', '')}".rstrip(": "),
            ))

    section = screen_capture_section(script)
    if section is None:
        return findings
    commands = [
        _norm(str(c)) for sample in section.get("samples") or [] if isinstance(sample, Mapping)
        for c in sample.get("commands") or [] if str(c).strip()
    ]
    if not commands:
        return findings
    labels = {_norm(str(s.get("label", ""))) for s in shots}
    cast = ""
    if storage.exists(f"{prefix}/terminal.cast"):
        cast = _norm(_cast_output(storage.read_bytes(f"{prefix}/terminal.cast")))
    for cmd in commands:
        if cmd not in labels and cmd not in cast:
            findings.append(Finding(
                gate=GATE, severity="major", item=f"{lesson_id}/{section.get('id', 'demo')}",
                message=f"script command not executed in the demo recording: {cmd!r}",
            ))
    return findings


def check_citations(lesson_id: str, script: Mapping[str, Any]) -> list[Finding]:
    known = {str(c.get("id")) for c in script.get("citations") or [] if isinstance(c, Mapping)}
    findings: list[Finding] = []
    for section in _sections(script):
        for cid in section.get("citations") or []:
            if str(cid) not in known:
                findings.append(Finding(
                    gate=GATE, severity="major", item=f"{lesson_id}/{section.get('id', '?')}",
                    message=f"citation {cid!r} is not in the script's citations list",
                ))
    return findings


def check_brand_claims(lesson_id: str, script: Mapping[str, Any]) -> list[Finding]:
    findings: list[Finding] = []
    for section in _sections(script):
        for sentence in _SENTENCE.split(str(section.get("narration") or "")):
            if BRAND in sentence.lower() and _BRAND_CLAIM.search(sentence):
                findings.append(Finding(
                    gate=GATE, severity="minor", item=f"{lesson_id}/{section.get('id', '?')}",
                    message=f"needs review: brand claim beyond brand-kit facts: {sentence.strip()!r}",
                ))
    return findings


# ================================================================ LLM review


class AccuracyIssueDraft(BaseModel):
    kind: str = "unsupported_claim"
    section: str | None = None
    quote: str = ""
    explanation: str = ""


class AccuracyReviewDraft(BaseModel):
    issues: list[AccuracyIssueDraft] = Field(default_factory=list)


def _script_text(script: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for section in _sections(script):
        parts.append(str(section.get("narration") or ""))
        for sample in section.get("samples") or []:
            if isinstance(sample, Mapping):
                parts.append(str(sample.get("code") or ""))
    return _norm("\n".join(parts))


def accuracy_cache_key(slug: str, lesson_id: str) -> str:
    return f"courses/{slug}/qa/{CACHE_DIR}/{lesson_id}.json"


class AccuracyReviewer(SubAgent):
    """Reviews one lesson's narration against its cited research.

    With ``storage`` and ``slug``, a completed review is cached in
    ``courses/<slug>/qa/accuracy_cache/<lesson_id>.json`` keyed by
    :meth:`fingerprint` (script content + research snippets + citations +
    prompt version + model) and reused while that is unchanged, unless
    ``force``. A failed review ("accuracy review unavailable") is not cached.
    """

    name = "qa_accuracy"
    role = "reviewer"

    def __init__(
        self,
        llm: LLMClient,
        *,
        retriever: ResearchRetriever | None = None,
        prompt_version: str = "v1",
        storage: FileStorage | None = None,
        slug: str | None = None,
        force: bool = False,
    ) -> None:
        super().__init__(llm, prompt_version=prompt_version)
        self.retriever = retriever
        self.storage = storage
        self.slug = slug
        self.force = force
        self.reviewed = 0  # lessons asked for
        self.reused = 0  # served from the cache (no LLM call)

    def fingerprint(self, script: Mapping[str, Any], snippets: Sequence[ResearchSnippet]) -> str:
        return fingerprint(
            "qa_accuracy",
            {
                "script": script,  # includes the citations list; timestamps are ignored
                "snippets": [
                    [getattr(s, "id", ""), list(getattr(s, "source_ids", []) or []), getattr(s, "kind", ""),
                     getattr(s, "text", "")]
                    for s in snippets
                ],
                "prompt_version": self.prompt_version,
                "model": route_model(self.llm, self.role),
            },
        )

    def _cached(self, lesson_id: str, fp: str) -> list[Finding] | None:
        if self.force or self.storage is None or not self.slug:
            return None
        key = accuracy_cache_key(self.slug, lesson_id)
        try:
            if not self.storage.exists(key):
                return None
            doc = json.loads(self.storage.read_bytes(key).decode("utf-8"))
            if not isinstance(doc, dict) or doc.get("fingerprint") != fp:
                return None
            return [Finding.model_validate(f) for f in doc.get("findings") or []]
        except (OSError, ValueError):  # ValidationError is a ValueError
            return None

    def _store(self, lesson_id: str, fp: str, findings: Sequence[Finding]) -> None:
        if self.storage is None or not self.slug:
            return
        doc = {
            "lesson_id": lesson_id,
            "fingerprint": fp,
            "findings": [f.model_dump(mode="json") for f in findings],
            "saved_at": utc_now().isoformat(),
        }
        self.storage.save(accuracy_cache_key(self.slug, lesson_id), (json.dumps(doc, indent=2) + "\n").encode("utf-8"))

    async def _snippets(self, script: Mapping[str, Any]) -> list[ResearchSnippet]:
        if self.retriever is None:
            return []
        cited = {str(c) for s in _sections(script) for c in s.get("citations") or []}
        out: list[ResearchSnippet] = []
        for s in getattr(self.retriever, "snippets", []):  # snippets of the cited sources first
            if cited.intersection(s.source_ids):
                out.append(s)
        query = f"{script.get('lesson_title', '')} " + " ".join(
            str(s.get("narration") or "") for s in _sections(script)
        )
        for s in await self.retriever.retrieve(query[:2000], k=MAX_SNIPPETS):
            if all(s.id != o.id for o in out):
                out.append(s)
        return out[:MAX_SNIPPETS]

    def build_messages(self, script: Mapping[str, Any], snippets: Sequence[ResearchSnippet]) -> list[dict[str, Any]]:
        citations = "\n".join(
            f"- [{c.get('id')}] {c.get('title', '')} {c.get('url', '')}".rstrip()
            for c in script.get("citations") or [] if isinstance(c, Mapping)
        ) or "(none)"
        snippet_text = "\n".join(
            f"- ({', '.join(s.source_ids) or s.kind}) {s.text}" for s in snippets
        ) or "(no research available)"
        narration = "\n\n".join(
            f"[{s.get('id', '?')}] {s.get('narration', '')}" for s in _sections(script) if s.get("narration")
        )
        messages = self.new_conversation()
        messages.append({"role": "user", "content": self.prompt(
            "review", lesson_id=script.get("lesson_id", ""), lesson_title=script.get("lesson_title", ""),
            citations=citations, snippets=snippet_text, narration=narration,
        )})
        return messages

    async def review(self, lesson_id: str, script: Mapping[str, Any]) -> list[Finding]:
        self.reviewed += 1
        try:
            snippets = await self._snippets(script)
            fp = self.fingerprint(script, snippets)
            cached = self._cached(lesson_id, fp)
            if cached is not None:
                self.reused += 1
                logger.info("%s: script and research unchanged; cached accuracy review reused", lesson_id)
                return cached
            draft, _ = await self.llm.complete_json(self.build_messages(script, snippets), AccuracyReviewDraft, role=self.role)
        except (BudgetExceededError, LLMConfigError, LLMAccountError):
            raise
        except LLMError as exc:
            # The review was requested but did not happen: accuracy is unverified,
            # so the finding is major and blocks publishing through this gate.
            return [Finding(gate=GATE, severity="major", item=lesson_id,
                            message=f"accuracy review unavailable; accuracy not verified ({exc})")]
        text = _script_text(script)
        findings: list[Finding] = []
        for issue in draft.issues:
            quote = _norm(issue.quote)
            if not quote or quote not in text:
                logger.info("%s: dropping accuracy issue with non-verbatim quote %r", lesson_id, issue.quote)
                continue
            kind = issue.kind if issue.kind in ISSUE_KINDS else "unsupported_claim"
            item = f"{lesson_id}/{issue.section}" if issue.section else lesson_id
            findings.append(Finding(
                gate=GATE, severity=ISSUE_SEVERITY[kind], item=item,
                message=f"{kind}: \"{quote}\" - {issue.explanation.strip()}",
            ))
        self._store(lesson_id, fp, findings)  # only completed reviews are cached
        return findings


# ================================================================ gate


def _deterministic(storage: FileStorage, slug: str, scripts: Mapping[str, Mapping[str, Any]]) -> list[Finding]:
    findings: list[Finding] = []
    for lesson_id, script in scripts.items():
        findings += check_demo_commands(storage, slug, lesson_id, script)
        findings += check_citations(lesson_id, script)
        findings += check_brand_claims(lesson_id, script)
    return findings


def _result(findings: list[Finding]) -> GateResult:
    passed = not any(f.severity in ("blocker", "major") for f in findings)
    return GateResult(gate=GATE, passed=passed, findings=findings)


async def check_accuracy_async(
    storage: FileStorage,
    slug: str,
    *,
    llm: LLMClient | None = None,
    retriever: ResearchRetriever | None = None,
    force: bool = False,
    stats: dict[str, int] | None = None,
) -> GateResult:
    """Run the accuracy gate; the LLM review runs only when ``llm`` is given.

    Per-lesson LLM reviews are cached under ``courses/<slug>/qa/accuracy_cache/``
    (``force`` re-reviews every lesson). ``stats`` (when given) receives
    ``{"total": lessons, "reused": cache hits}``.
    """
    scripts = load_scripts(storage, slug)
    findings = _deterministic(storage, slug, scripts)
    if llm is not None and scripts:
        if retriever is None:
            try:
                retriever, _, _ = LexicalResearchRetriever.from_storage(storage, slug)
            except Exception as exc:  # no research: review without snippets
                logger.warning("accuracy review without research for %s: %s", slug, exc)
        reviewer = AccuracyReviewer(llm, retriever=retriever, storage=storage, slug=slug, force=force)
        try:
            for lesson_id, script in scripts.items():
                findings += await reviewer.review(lesson_id, script)
        finally:
            if stats is not None:
                stats.update(total=reviewer.reviewed, reused=reviewer.reused)
        logger.info("%s", reuse_line(f"{slug}: accuracy review", reviewer.reused, reviewer.reviewed))
    return _result(findings)


def check_accuracy(
    storage: FileStorage,
    slug: str,
    *,
    llm: LLMClient | None = None,
    retriever: ResearchRetriever | None = None,
    force: bool = False,
    stats: dict[str, int] | None = None,
) -> GateResult:
    """Synchronous wrapper; inside a running event loop use :func:`check_accuracy_async`."""
    if llm is None:
        return _result(_deterministic(storage, slug, load_scripts(storage, slug)))
    return asyncio.run(check_accuracy_async(storage, slug, llm=llm, retriever=retriever, force=force, stats=stats))


__all__ = [
    "AccuracyReviewer",
    "accuracy_cache_key",
    "check_accuracy",
    "check_accuracy_async",
    "check_brand_claims",
    "check_citations",
    "check_demo_commands",
    "load_scripts",
]
