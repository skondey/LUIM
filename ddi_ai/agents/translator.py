"""Translator sub-agent (task 31.4): lesson scripts and quizzes into other languages.

Inputs / outputs (``FileStorage`` keys)::

    courses/<slug>/scripts/<lesson_id>.json          -> courses/<slug>/scripts/<lang>/<lesson_id>.json
    courses/<slug>/quizzes/<quiz_id>.json            -> courses/<slug>/quizzes/<lang>/<quiz_id>.json
    (captions)                                       -> courses/<slug>/captions/<lang>/<lesson_id>.vtt
    courses/<slug>/glossary.json                     per-course glossary (optional)

What is translated: script ``course_title`` / ``lesson_title``, each section's
``narration`` and sample ``caption``; quiz text fields (see
:data:`QUIZ_TEXT_KEYS`). Never translated: code, commands, ids, section names
and attributes. Inside translated text, fenced code blocks, inline code,
shell command lines (``$ ...``), HTML comment section markers
(``<!-- section: ... -->``) and ``[[...]]`` markers are replaced by ``⟦n⟧``
tokens before the LLM sees the text and restored afterwards. A segment whose
tokens do not come back intact keeps its source text and is reported.

Glossary format::

    {"do_not_translate": ["Docker", "kubectl"],
     "terms": {"es": {"container": "contenedor"}}}

Regulated domains (law, medicine, finance, ...) and documents already marked
``review_required`` get ``review_required: true`` on the translation: a
qualified human must review it before publishing.

Caption timings come from the source script; rebuild captions from the
narration audio once the translated narration has been synthesized.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from ddi_ai.agents.base import SubAgent
from ddi_ai.i18n import language_name, normalize_language
from ddi_ai.llm.client import LLMClient
from ddi_ai.llm.errors import BudgetExceededError, LLMAccountError, LLMConfigError, LLMError
from ddi_ai.models.base import utc_now
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

REGULATED_DOMAINS = frozenset(
    {"law", "legal", "medicine", "medical", "health", "healthcare", "nursing", "pharmacy",
     "finance", "financial", "accounting", "tax", "safety", "psychology"}
)
QUIZ_TEXT_KEYS = frozenset(
    {"title", "prompt", "stem", "question", "text", "explanation", "rationale", "feedback", "hint",
     "description", "brief", "caption", "instructions", "label", "scenario"}
)
QUIZ_SKIP_KEYS = frozenset(
    {"id", "code", "commands", "command", "language", "kind", "type", "solution", "solution_code",
     "expected_output", "regex", "pattern", "answer_regex"}
)
TOKEN = "⟦{}⟧"
_TOKEN = re.compile(r"⟦(\d+)⟧")
_PROTECTED = re.compile(
    r"(`{3,}|~{3,})[\s\S]*?\1"  # fenced code block
    r"|`[^`\n]+`"  # inline code
    r"|<!--[\s\S]*?-->"  # section markers / HTML comments
    r"|\[\[[^\]\n]*\]\]"  # [[marker]]
    r"|^[ \t]*\$ [^\n]*$",  # shell command line
    re.MULTILINE,
)
MAX_BATCH_SEGMENTS = 30
MAX_BATCH_CHARS = 6000


class ProtectedSpanError(ValueError):
    """A translation lost, duplicated or invented a protected-span token."""


def protect(text: str) -> tuple[str, list[str]]:
    """Replace code, commands and markers by ``⟦n⟧`` tokens. Returns ``(masked, spans)``."""
    spans: list[str] = []

    def sub(m: re.Match[str]) -> str:
        spans.append(m.group(0))
        return TOKEN.format(len(spans) - 1)

    return _PROTECTED.sub(sub, text), spans


def restore(masked: str, spans: list[str]) -> str:
    """Put protected spans back. Every token must appear exactly once."""
    found = [int(n) for n in _TOKEN.findall(masked)]
    if sorted(found) != list(range(len(spans))):
        raise ProtectedSpanError(f"expected tokens 0..{len(spans) - 1} once each, got {found}")
    return _TOKEN.sub(lambda m: spans[int(m.group(1))], masked)


# ------------------------------------------------------------------ glossary


@dataclass
class Glossary:
    terms: dict[str, dict[str, str]] = field(default_factory=dict)  # lang -> {source: target}
    do_not_translate: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Glossary:
        terms: dict[str, dict[str, str]] = {}
        for lang, mapping in dict(data.get("terms") or {}).items():
            if isinstance(mapping, Mapping):
                terms[normalize_language(lang)] = {str(k): str(v) for k, v in mapping.items()}
        keep = [str(t) for t in data.get("do_not_translate") or [] if str(t).strip()]
        return cls(terms, keep)

    def for_language(self, lang: str) -> dict[str, str]:
        return dict(self.terms.get(normalize_language(lang), {}))


def glossary_key(course_slug: str) -> str:
    return f"courses/{course_slug}/glossary.json"


def load_glossary(storage: FileStorage, course_slug: str) -> Glossary:
    key = glossary_key(course_slug)
    if not storage.exists(key):
        return Glossary()
    return Glossary.from_dict(json.loads(storage.read_bytes(key)))


def script_key(course_slug: str, lesson_id: str, language: str | None = None) -> str:
    sub = f"{normalize_language(language)}/" if language else ""
    return f"courses/{course_slug}/scripts/{sub}{lesson_id}.json"


def quiz_key(course_slug: str, quiz_id: str, language: str | None = None) -> str:
    sub = f"{normalize_language(language)}/" if language else ""
    return f"courses/{course_slug}/quizzes/{sub}{quiz_id}.json"


def captions_key(course_slug: str, lesson_id: str, language: str) -> str:
    return f"courses/{course_slug}/captions/{normalize_language(language)}/{lesson_id}.vtt"


# --------------------------------------------------------------------- LLM IO


class Segment(BaseModel):
    id: str
    text: str


class TranslationBatch(BaseModel):
    segments: list[Segment] = Field(default_factory=list)


@dataclass
class TranslationResult:
    document: dict[str, Any]
    language: str
    warnings: list[str]
    review_required: bool
    review_reason: str | None
    segments: int


def review_reason_for(doc: Mapping[str, Any], domain: str | None = None) -> str | None:
    dom = (domain or str(doc.get("domain") or "")).strip().lower()
    if doc.get("review_required"):
        return str(doc.get("review_reason") or "source marked for expert review") + "; translation needs review too"
    if dom in REGULATED_DOMAINS:
        return f"{dom} is a regulated domain: a qualified reviewer must check the translation"
    return None


def _word_count(text: str) -> int:
    return len(re.findall(r"\w+", text, re.UNICODE))


class Translator(SubAgent):
    """LLM translation of narration, titles and quiz text with protected code/markers."""

    name = "translator"
    role = "translator"

    def __init__(
        self,
        llm: LLMClient,
        *,
        storage: FileStorage | None = None,
        prompt_version: str = "v1",
        max_batch_segments: int = MAX_BATCH_SEGMENTS,
        max_batch_chars: int = MAX_BATCH_CHARS,
    ) -> None:
        super().__init__(llm, prompt_version=prompt_version)
        self.storage = storage
        self.max_batch_segments = max_batch_segments
        self.max_batch_chars = max_batch_chars

    # -- core --------------------------------------------------------------

    def build_messages(
        self, segments: list[dict[str, str]], target: str, *, source: str, glossary: Glossary, domain: str
    ) -> list[dict[str, Any]]:
        terms = glossary.for_language(target)
        messages = self.new_conversation()
        messages.append({
            "role": "user",
            "content": self.prompt(
                "translate",
                source_language=language_name(source),
                target_language=f"{language_name(target)} ({target})",
                domain=domain or "general",
                glossary=json.dumps(terms, ensure_ascii=False) if terms else "(none)",
                keep_terms=json.dumps(glossary.do_not_translate, ensure_ascii=False) if glossary.do_not_translate else "(none)",
                segments=json.dumps(segments, ensure_ascii=False),
            ),
        })
        return messages

    def _batches(self, items: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
        batches: list[list[tuple[str, str]]] = []
        cur: list[tuple[str, str]] = []
        size = 0
        for sid, text in items:
            if cur and (len(cur) >= self.max_batch_segments or size + len(text) > self.max_batch_chars):
                batches.append(cur)
                cur, size = [], 0
            cur.append((sid, text))
            size += len(text)
        if cur:
            batches.append(cur)
        return batches

    async def translate_texts(
        self,
        texts: Mapping[str, str],
        target: str,
        *,
        source: str = "en",
        glossary: Glossary | None = None,
        domain: str = "",
    ) -> tuple[dict[str, str], list[str]]:
        """Translate ``{segment_id: text}``. Failed segments keep the source text (with a warning)."""
        target, source = normalize_language(target), normalize_language(source)
        glossary = glossary or Glossary()
        out = dict(texts)
        warnings: list[str] = []
        masked: dict[str, tuple[str, list[str]]] = {}
        for sid, text in texts.items():
            if text and text.strip():
                masked[sid] = protect(text)
        if target == source or not masked:
            return out, warnings

        items = [(sid, m[0]) for sid, m in masked.items()]
        for batch in self._batches(items):
            payload = [{"id": sid, "text": text} for sid, text in batch]
            try:
                result, _ = await self.llm.complete_json(
                    self.build_messages(payload, target, source=source, glossary=glossary, domain=domain),
                    TranslationBatch,
                    role=self.role,
                )
            except (BudgetExceededError, LLMConfigError, LLMAccountError):
                raise
            except LLMError as exc:
                warnings.append(f"translation batch of {len(batch)} segment(s) failed ({exc}); source text kept")
                continue
            got = {s.id: s.text for s in result.segments}
            for sid, _ in batch:
                if sid not in got or not got[sid].strip():
                    warnings.append(f"{sid}: no translation returned; source text kept")
                    continue
                try:
                    out[sid] = restore(got[sid], masked[sid][1])
                except ProtectedSpanError as exc:
                    warnings.append(f"{sid}: code/markers not preserved ({exc}); source text kept")
                    continue
                warnings.extend(self._glossary_issues(sid, texts[sid], out[sid], target, glossary))
        return out, warnings

    @staticmethod
    def _glossary_issues(sid: str, src: str, dst: str, target: str, glossary: Glossary) -> list[str]:
        issues = []
        for term in glossary.do_not_translate:
            if term in src and term not in dst:
                issues.append(f"{sid}: do-not-translate term {term!r} missing from the translation")
        for term, wanted in glossary.for_language(target).items():
            if term.lower() in src.lower() and wanted.lower() not in dst.lower():
                issues.append(f"{sid}: glossary term {term!r} should be {wanted!r}")
        return issues

    # -- documents ---------------------------------------------------------

    async def translate_script(
        self, doc: Mapping[str, Any], target: str, *, glossary: Glossary | None = None, source: str | None = None
    ) -> TranslationResult:
        """Translate a ``LessonScriptDocument`` JSON dict. Section ids, markers, code and timings are kept."""
        target = normalize_language(target)
        source = normalize_language(source or str(doc.get("language") or "en"))
        out: dict[str, Any] = json.loads(json.dumps(doc))
        texts: dict[str, str] = {}
        for key in ("course_title", "lesson_title"):
            if isinstance(out.get(key), str):
                texts[key] = out[key]
        for i, section in enumerate(out.get("sections") or []):
            texts[f"sections.{i}.narration"] = str(section.get("narration") or "")
            for j, sample in enumerate(section.get("samples") or []):
                if sample.get("caption"):
                    texts[f"sections.{i}.samples.{j}.caption"] = str(sample["caption"])
        translated, warnings = await self.translate_texts(
            texts, target, source=source, glossary=glossary, domain=str(doc.get("domain") or "")
        )
        for key in ("course_title", "lesson_title"):
            if key in translated:
                out[key] = translated[key]
        for i, section in enumerate(out.get("sections") or []):
            section["narration"] = translated[f"sections.{i}.narration"]
            section["word_count"] = _word_count(section["narration"])
            for j, sample in enumerate(section.get("samples") or []):
                k = f"sections.{i}.samples.{j}.caption"
                if k in translated:
                    sample["caption"] = translated[k]
        return self._finish(out, doc, target, source, warnings, len(texts))

    async def translate_quiz(
        self,
        quiz: Mapping[str, Any],
        target: str,
        *,
        glossary: Glossary | None = None,
        source: str | None = None,
        domain: str | None = None,
    ) -> TranslationResult:
        """Translate the text fields of a quiz JSON dict (questions, options, explanations)."""
        target = normalize_language(target)
        source = normalize_language(source or str(quiz.get("language") or "en"))
        out: dict[str, Any] = json.loads(json.dumps(quiz))
        slots: dict[str, tuple[Any, Any]] = {}

        def walk(node: Any, path: str) -> None:
            if isinstance(node, dict):
                for k, v in node.items():
                    if k in QUIZ_SKIP_KEYS or k.endswith("_id") or k.endswith("_ids"):
                        continue
                    p = f"{path}.{k}" if path else k
                    if isinstance(v, str) and k in QUIZ_TEXT_KEYS:
                        slots[p] = (node, k)
                    elif isinstance(v, list) and k in QUIZ_TEXT_KEYS | {"options", "choices", "answers"}:
                        for i, item in enumerate(v):
                            if isinstance(item, str):
                                slots[f"{p}.{i}"] = (v, i)
                            else:
                                walk(item, f"{p}.{i}")
                    else:
                        walk(v, p)
            elif isinstance(node, list):
                for i, item in enumerate(node):
                    walk(item, f"{path}.{i}")

        walk(out, "")
        texts = {p: str(container[k]) for p, (container, k) in slots.items()}
        translated, warnings = await self.translate_texts(
            texts, target, source=source, glossary=glossary, domain=domain or str(quiz.get("domain") or "")
        )
        for p, (container, k) in slots.items():
            container[k] = translated[p]
        return self._finish(out, quiz, target, source, warnings, len(texts), domain=domain)

    def _finish(
        self,
        out: dict[str, Any],
        original: Mapping[str, Any],
        target: str,
        source: str,
        warnings: list[str],
        segments: int,
        *,
        domain: str | None = None,
    ) -> TranslationResult:
        reason = review_reason_for(original, domain)
        if reason is None and warnings:
            reason = "some segments could not be translated cleanly; see translation.warnings"
        out["language"] = target
        out["translation"] = {
            "source_language": source,
            "target_language": target,
            "translated_at": utc_now().isoformat(),
            "prompt_version": self.prompt_version,
            "review_required": reason is not None,
            "review_reason": reason,
            "warnings": list(warnings),
        }
        if reason is not None:
            out["review_required"] = True
            out["review_reason"] = reason
        return TranslationResult(out, target, warnings, reason is not None, reason, segments)

    # -- storage -----------------------------------------------------------

    def _store(self) -> FileStorage:
        if self.storage is None:
            raise ValueError("Translator needs storage= for file-based translation")
        return self.storage

    async def translate_lesson(self, course_slug: str, lesson_id: str, target: str) -> TranslationResult:
        """Read ``scripts/<id>.json``, write ``scripts/<lang>/<id>.json`` and ``captions/<lang>/<id>.vtt``."""
        storage = self._store()
        doc = json.loads(storage.read_bytes(script_key(course_slug, lesson_id)))
        result = await self.translate_script(doc, target, glossary=load_glossary(storage, course_slug))
        storage.save(
            script_key(course_slug, lesson_id, result.language),
            json.dumps(result.document, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        vtt = translated_captions(result.document)
        if vtt is not None:
            storage.save(captions_key(course_slug, lesson_id, result.language), vtt.encode("utf-8"))
        return result

    async def translate_quiz_file(
        self, course_slug: str, quiz_id: str, target: str, *, domain: str | None = None
    ) -> TranslationResult:
        """Read ``quizzes/<id>.json``, write ``quizzes/<lang>/<id>.json``."""
        storage = self._store()
        quiz = json.loads(storage.read_bytes(quiz_key(course_slug, quiz_id)))
        result = await self.translate_quiz(quiz, target, glossary=load_glossary(storage, course_slug), domain=domain)
        storage.save(
            quiz_key(course_slug, quiz_id, result.language),
            json.dumps(result.document, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        return result


def translated_captions(doc: Mapping[str, Any]) -> str | None:
    """WebVTT for a (translated) script from section timings, via the video captions builder."""
    try:
        from ddi_ai.video_pipeline.captions import CaptionSpan, webvtt_for
    except ImportError:  # pragma: no cover - video pipeline not installed
        return None
    spans = []
    for s in doc.get("sections") or []:
        text = re.sub(r"<!--[\s\S]*?-->", " ", str(s.get("narration") or ""))  # markers are not spoken
        text = re.sub(r"\s+", " ", text).strip()
        start, end = float(s.get("start_seconds", 0.0)), float(s.get("end_seconds", 0.0))
        if text and end > start:
            spans.append(CaptionSpan(start, end, text))
    return webvtt_for(spans) if spans else None
