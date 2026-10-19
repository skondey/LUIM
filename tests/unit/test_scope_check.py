"""SCOPE CHECK phase (task 31.1)."""

from __future__ import annotations

import json

import pytest

from ddi_ai.models.run import GenerationRun
from ddi_ai.orchestrator.agent import PhaseContext
from ddi_ai.orchestrator.scope_check import (
    AMBIGUITY_TABLE,
    ScopeCheckHandler,
    assess,
    normalize_term,
)


def ctx(program: str, mode: str = "auto", **params) -> PhaseContext:
    return PhaseContext(run=GenerationRun(program_name=program, mode=mode, params=params), state={}, config=None)


@pytest.mark.parametrize("term", ["Java", "Go", "R", "Swift", "Rust", "Spring", "Mercury", "Apache",
                                  "Python", "Contracts", "Accounting", "Engineering", "Biology", "Marketing"])
def test_table_terms_are_ambiguous(term):
    result = assess(term)
    assert result.ambiguous and result.source == "table"
    assert len(result.interpretations) >= 2 and result.question


def test_normalization_ignores_filler_but_keeps_qualifiers():
    assert normalize_term("Python for Beginners") == "python"
    assert assess("Python course").ambiguous
    assert not assess("JavaScript").ambiguous
    assert not assess("Docker").ambiguous


def test_java_offers_javascript_and_accounting_offers_branches():
    labels = [i.label for i in assess("Java").interpretations]
    assert any("JavaScript" in x for x in labels)
    programs = {i.program for i in assess("Accounting").interpretations}
    assert {"Financial Accounting", "Managerial Accounting", "Cost Accounting"} <= programs


def test_auto_mode_picks_top_and_never_asks():
    asked = []
    c = ctx("Java")
    ScopeCheckHandler(ask=lambda q, o: asked.append(q) or "2")(c)
    assert asked == []
    top = AMBIGUITY_TABLE["java"][1][0]
    assert c.run.params["resolved_program"] == top.program
    assert c.state["scope_check"]["ambiguous"] is True and c.state["scope_check"]["asked"] is False
    assert any("auto-picked" in e.message for e in c.run.logs)
    json.dumps(c.state)  # JSON-safe


def test_review_mode_asks_once_and_uses_answer():
    calls = []

    def ask(question, options):
        calls.append(options)
        return "2"

    c = ctx("Java", mode="review")
    handler = ScopeCheckHandler(ask=ask)
    handler(c)
    assert len(calls) == 1
    assert c.run.params["resolved_program"] == "JavaScript"
    handler(c)  # re-run (e.g. resume): no second question, answer kept
    assert len(calls) == 1
    assert c.run.params["resolved_program"] == "JavaScript"


@pytest.mark.parametrize("answer", [None, "", "nonsense"])
def test_unusable_answer_falls_back_to_top(answer):
    c = ctx("Go", mode="review")
    ScopeCheckHandler(ask=lambda q, o: answer)(c)
    assert c.run.params["resolved_program"] == AMBIGUITY_TABLE["go"][1][0].program


def test_unambiguous_keeps_program_name():
    c = ctx("Kubernetes", mode="review")
    ScopeCheckHandler(ask=lambda q, o: pytest.fail("must not ask"))(c)
    assert c.run.params["resolved_program"] == "Kubernetes"
    assert c.state["scope_check"]["ambiguous"] is False


def test_preset_resolved_program_is_respected():
    c = ctx("Java", mode="review", resolved_program="JavaScript")
    ScopeCheckHandler(ask=lambda q, o: pytest.fail("must not ask"))(c)
    assert c.run.params["resolved_program"] == "JavaScript"


def test_classifier_used_when_table_misses_and_errors_ignored():
    verdict = {"ambiguous": True, "question": "Which Mars?",
               "interpretations": [{"label": "Mars (planet)", "program": "Planet Mars"}, "Mars (chocolate)"]}
    c = ctx("Mars")
    ScopeCheckHandler(classifier=lambda p: verdict)(c)
    assert c.state["scope_check"]["source"] == "classifier"
    assert c.run.params["resolved_program"] == "Planet Mars"

    def broken(_):
        raise RuntimeError("llm down")

    c2 = ctx("Mars")
    ScopeCheckHandler(classifier=broken)(c2)
    assert c2.run.params["resolved_program"] == "Mars"


def test_table_takes_precedence_over_classifier():
    c = ctx("Python")
    ScopeCheckHandler(classifier=lambda p: pytest.fail("classifier not needed"))(c)
    assert c.state["scope_check"]["source"] == "table"
