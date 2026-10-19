"""SCOPE CHECK phase (task 31.1, Req 2.2 / 2.3).

Detects ambiguous program names ("Java", "Go", "Python", "Accounting", ...)
and resolves them to one interpretation before SPEC:

1. A deterministic ambiguity table (:data:`AMBIGUITY_TABLE`) is checked first.
2. If the table has no entry, an optional classifier (e.g. a cheap LLM, see
   :func:`make_llm_classifier`) may report ``{ambiguous, interpretations[], question}``.
   Classifier errors never fail the run: the name is treated as unambiguous.
3. At most **one** clarifying question is asked per run. It goes through the
   injectable ``ask(question, options) -> str | None`` callback, only in
   ``review`` mode (or when ``interactive=True``). ``auto`` mode, a missing
   callback, ``None`` or an unrecognised answer pick the top interpretation and
   log the choice.

Outputs: ``ctx.state["scope_check"]`` (JSON-safe) and
``ctx.run.params["resolved_program"]``. A ``resolved_program`` already present
in ``run.params`` (set by the caller) is respected and nothing is asked.

Enabling the phase
------------------
``build_default_handlers(live=True)`` registers :class:`ScopeCheckHandler`, but the
orchestrator only runs phases listed in ``enabled_phases``. ``scope_check`` is
now in ``OPTIONAL_PHASES`` of :mod:`ddi_ai.orchestrator.agent`, so
``enabled_phases_for`` enables it whenever the handler is registered (live
runs). Without a handler (offline defaults) it is still skipped. Historical
options were:

* pass it explicitly::

      OrchestratorAgent(config, handlers=handlers,
                        enabled_phases=(*enabled_phases_for(handlers), "scope_check"))

* or add ``"scope_check"`` to ``OPTIONAL_PHASES`` in ``agent.py`` (one-line
  change) so ``enabled_phases_for`` enables it whenever the handler is
  registered. A config switch (proposed: ``orchestrator.scope_check: true``)
  would need a new field in :mod:`ddi_ai.config.schema` (``extra="forbid"``)
  that the CLI maps to one of the two options above.

Note: SCOPE CHECK runs after UNDERSTAND, so ``resolved_program`` steers SPEC and
later phases (and re-runs of research), not the research already done.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # avoid an import cycle with agent.py / phases.py
    from ddi_ai.orchestrator.agent import PhaseContext

logger = logging.getLogger("ddi_ai.orchestrator.scope_check")

AskCallback = Callable[[str, list[str]], "str | None"]


@dataclass(frozen=True)
class Interpretation:
    label: str  # shown to the user
    program: str  # resolved program name passed to later phases
    description: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"label": self.label, "program": self.program, "description": self.description}


@dataclass(frozen=True)
class ScopeAssessment:
    ambiguous: bool
    interpretations: list[Interpretation] = field(default_factory=list)
    question: str = ""
    source: str = "none"  # "table" | "classifier" | "none"

    def to_dict(self) -> dict[str, Any]:
        return {
            "ambiguous": self.ambiguous,
            "interpretations": [i.to_dict() for i in self.interpretations],
            "question": self.question,
            "source": self.source,
        }


Classifier = Callable[[str], "ScopeAssessment | Mapping[str, Any] | None"]


def _i(label: str, program: str, description: str = "") -> Interpretation:
    return Interpretation(label, program, description)


# Keys are normalized program names; the first interpretation is the default.
AMBIGUITY_TABLE: dict[str, tuple[str, tuple[Interpretation, ...]]] = {
    "java": ("Did you mean the Java programming language or JavaScript?", (
        _i("Java (programming language)", "Java Programming Language", "JVM language, OOP, Spring ecosystem"),
        _i("JavaScript", "JavaScript", "Web language for browsers and Node.js"),
    )),
    "go": ("Did you mean the Go programming language or the board game Go?", (
        _i("Go (programming language)", "Go Programming Language (Golang)"),
        _i("Go (board game)", "Go Board Game (Baduk/Weiqi)"),
    )),
    "r": ("Did you mean the R language for statistics?", (
        _i("R (statistics language)", "R Programming for Statistics and Data Analysis"),
        _i("R Markdown / reporting", "R Markdown Reporting"),
    )),
    "swift": ("Did you mean Apple's Swift language or the SWIFT banking network?", (
        _i("Swift (programming language)", "Swift Programming Language (iOS/macOS)"),
        _i("SWIFT (interbank messaging)", "SWIFT Interbank Messaging Network"),
    )),
    "rust": ("Did you mean the Rust programming language or the game Rust?", (
        _i("Rust (programming language)", "Rust Programming Language"),
        _i("Rust (video game)", "Rust Video Game"),
        _i("Rust / corrosion (metallurgy)", "Corrosion and Rust Prevention"),
    )),
    "spring": ("Did you mean the Spring Framework (Java)?", (
        _i("Spring Framework / Spring Boot", "Spring Framework and Spring Boot (Java)"),
        _i("Spring (mechanical springs)", "Mechanical Spring Design"),
    )),
    "mercury": ("Which Mercury: the planet, the element, or the programming language?", (
        _i("Mercury (planet)", "Planet Mercury (Astronomy)"),
        _i("Mercury (chemical element)", "Mercury (Chemical Element)"),
        _i("Mercury (programming language)", "Mercury Logic Programming Language"),
    )),
    "apache": ("Which Apache: the HTTP Server or the Apache Software Foundation projects?", (
        _i("Apache HTTP Server", "Apache HTTP Server Administration"),
        _i("Apache Software Foundation ecosystem", "Apache Software Foundation Projects (Kafka, Spark, ...)"),
        _i("Apache (Native American peoples)", "History of the Apache Peoples"),
    )),
    "python": ("Did you mean the Python programming language or the snake?", (
        _i("Python (programming language)", "Python Programming Language"),
        _i("Python (snake)", "Pythons (Snake Biology and Care)"),
    )),
    "contracts": ("Which kind of contracts: contract law or smart contracts?", (
        _i("Contract law", "Contract Law Fundamentals"),
        _i("Smart contracts (blockchain)", "Smart Contracts (Solidity / Blockchain)"),
        _i("Contract management (business)", "Business Contract Management"),
    )),
    "accounting": ("Which area of accounting: financial, managerial or cost accounting?", (
        _i("Financial accounting", "Financial Accounting"),
        _i("Managerial accounting", "Managerial Accounting"),
        _i("Cost accounting", "Cost Accounting"),
    )),
    "engineering": ("Engineering is very broad. Which discipline do you want?", (
        _i("Software engineering", "Software Engineering"),
        _i("Mechanical engineering", "Mechanical Engineering Fundamentals"),
        _i("Electrical engineering", "Electrical Engineering Fundamentals"),
        _i("Civil engineering", "Civil Engineering Fundamentals"),
    )),
    "biology": ("Biology is broad. Which area do you want?", (
        _i("General / cell biology", "General Biology (Cell Biology Foundations)"),
        _i("Molecular biology & genetics", "Molecular Biology and Genetics"),
        _i("Ecology & evolution", "Ecology and Evolution"),
    )),
    "marketing": ("Which kind of marketing?", (
        _i("Digital marketing", "Digital Marketing"),
        _i("Marketing fundamentals (strategy)", "Marketing Strategy Fundamentals"),
        _i("Content & social media marketing", "Content and Social Media Marketing"),
    )),
}

# Generic words that do not disambiguate ("Python course" is still ambiguous).
_FILLER = re.compile(
    r"\b(course|courses|class|tutorial|basics|fundamentals|intro|introduction|to|for|beginners?|101|the|learn|learning)\b"
)


def normalize_term(program: str) -> str:
    text = re.sub(r"[^a-z0-9+#]+", " ", program.lower())
    text = _FILLER.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def table_lookup(program: str) -> ScopeAssessment | None:
    entry = AMBIGUITY_TABLE.get(normalize_term(program))
    if entry is None:
        return None
    question, interps = entry
    return ScopeAssessment(True, list(interps), question, "table")


def _coerce(result: ScopeAssessment | Mapping[str, Any] | None) -> ScopeAssessment | None:
    if result is None or isinstance(result, ScopeAssessment):
        return result
    interps: list[Interpretation] = []
    for raw in result.get("interpretations") or []:
        if isinstance(raw, str) and raw.strip():
            interps.append(Interpretation(raw.strip(), raw.strip()))
        elif isinstance(raw, Mapping):
            label = str(raw.get("label") or raw.get("program") or "").strip()
            if label:
                interps.append(Interpretation(label, str(raw.get("program") or label).strip(),
                                              str(raw.get("description") or "")))
    ambiguous = bool(result.get("ambiguous")) and len(interps) >= 2
    return ScopeAssessment(ambiguous, interps if ambiguous else [], str(result.get("question") or "") if ambiguous else "",
                           "classifier")


def assess(program: str, classifier: Classifier | None = None) -> ScopeAssessment:
    """Table first, then the optional classifier; never raises."""
    hit = table_lookup(program)
    if hit is not None:
        return hit
    if classifier is not None:
        try:
            result = _coerce(classifier(program))
        except Exception as exc:  # a broken classifier must not fail the run
            logger.warning("scope classifier failed for %r: %s", program, exc)
            result = None
        if result is not None:
            return result
    return ScopeAssessment(False)


def _match_answer(answer: str | None, interps: list[Interpretation]) -> Interpretation | None:
    if answer is None:
        return None
    text = answer.strip()
    if not text:
        return None
    if text.isdigit() and 1 <= int(text) <= len(interps):
        return interps[int(text) - 1]
    low = text.casefold()
    for it in interps:
        if low in (it.label.casefold(), it.program.casefold()):
            return it
    return None


class ScopeCheckHandler:
    """Phase handler for ``scope_check``. Deterministic unless ``classifier`` is given."""

    def __init__(
        self,
        *,
        ask: AskCallback | None = None,
        classifier: Classifier | None = None,
        interactive: bool = False,
    ) -> None:
        self.ask = ask
        self.classifier = classifier
        self.interactive = interactive

    def __call__(self, ctx: PhaseContext) -> None:
        run = ctx.run
        program = run.program_name
        previous = ctx.state.get("scope_check") or {}
        preset = run.params.get("resolved_program")
        if isinstance(preset, str) and preset.strip() and not previous:
            ctx.state["scope_check"] = {
                "program_name": program, "ambiguous": False, "interpretations": [], "question": "",
                "source": "preset", "asked": False, "answer": None, "resolved_program": preset,
            }
            run.log("scope check: using preset resolved program", resolved_program=preset)
            return

        if previous.get("asked") and previous.get("program_name") == program and previous.get("resolved_program"):
            # Re-run after resume: keep the user's earlier answer, never ask twice.
            run.params["resolved_program"] = previous["resolved_program"]
            run.log("scope check: reusing earlier resolution", resolved_program=previous["resolved_program"])
            return

        result = assess(program, self.classifier)
        state: dict[str, Any] = {"program_name": program, **result.to_dict(),
                                 "asked": False, "answer": None, "resolved_program": program}
        if result.ambiguous and result.interpretations:
            chosen = result.interpretations[0]
            # Max one question per run (also across resume).
            already_asked = bool(previous.get("asked")) or bool(run.params.get("scope_question_asked"))
            may_ask = self.ask is not None and (run.mode == "review" or self.interactive)
            if may_ask and not already_asked:
                options = [i.label for i in result.interpretations]
                state["asked"] = True
                run.params["scope_question_asked"] = True
                try:
                    answer = self.ask(result.question, options)  # type: ignore[misc]
                except Exception as exc:
                    logger.warning("scope question callback failed: %s", exc)
                    answer = None
                state["answer"] = answer
                picked = _match_answer(answer, result.interpretations)
                if picked is not None:
                    chosen = picked
                    run.log("scope check: user chose interpretation", choice=chosen.label)
                else:
                    run.log("scope check: no usable answer, using top interpretation",
                            level="WARNING", choice=chosen.label)
            else:
                run.log("scope check: ambiguous program, auto-picked top interpretation",
                        choice=chosen.label, question=result.question,
                        options=[i.label for i in result.interpretations])
            state["resolved_program"] = chosen.program
            state["chosen"] = chosen.to_dict()
        else:
            run.log("scope check: program is unambiguous", source=result.source)
        ctx.state["scope_check"] = state
        run.params["resolved_program"] = state["resolved_program"]


# ------------------------------------------------------- LLM classifier


def make_llm_classifier(llm: Any, role: str | None = "cheap") -> Classifier:
    """Wrap an :class:`~ddi_ai.llm.client.LLMClient` as a synchronous classifier.

    Uses ``complete_json`` with a small schema. Must not be called from inside a
    running event loop (handlers run synchronously).
    """
    from pydantic import BaseModel, Field

    class _Interp(BaseModel):
        label: str
        program: str
        description: str = ""

    class _Verdict(BaseModel):
        ambiguous: bool
        interpretations: list[_Interp] = Field(default_factory=list)
        question: str = ""

    def classify(program: str) -> Mapping[str, Any]:
        messages = [
            {"role": "system", "content": (
                "Decide if a course topic name is ambiguous (several unrelated meanings or far too broad). "
                "Reply JSON: ambiguous, interpretations (most likely first, max 4), question (one sentence).")},
            {"role": "user", "content": f"Course topic: {program}"},
        ]
        verdict, _ = asyncio.run(llm.complete_json(messages, _Verdict, role))
        return verdict.model_dump()

    return classify


__all__ = [
    "AMBIGUITY_TABLE",
    "Interpretation",
    "ScopeAssessment",
    "ScopeCheckHandler",
    "assess",
    "make_llm_classifier",
    "normalize_term",
    "table_lookup",
]
