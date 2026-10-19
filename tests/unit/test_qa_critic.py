"""QA Critic (task 24.4): voice gate, review flags, approvals, report + publish_allowed."""

from __future__ import annotations

import asyncio
import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ddi_ai.agents.qa_critic import (
    QACritic,
    QAReport,
    ReviewItem,
    apply_approvals,
    blocking_reasons,
    check_voice_fidelity,
    collect_review_items,
    load_approvals,
    report_keys,
    review_gate,
)
from ddi_ai.qa.findings import Finding, GateResult
from ddi_ai.storage.files import LocalFileStorage

SLUG = "docker"


@pytest.fixture
def storage(tmp_path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


def _save(storage, key, data) -> None:
    storage.save(key, json.dumps(data).encode())


def test_voice_gate_skipped_when_no_narration(storage):
    gate, items = check_voice_fidelity(storage, SLUG)
    assert gate.passed and items == []
    assert [f.severity for f in gate.findings] == ["minor"]
    assert "skipped" in gate.findings[0].message


def test_voice_gate_fails_when_narration_without_report(storage):
    storage.save(f"courses/{SLUG}/narration/s01e01.wav", b"RIFF")
    gate, _ = check_voice_fidelity(storage, SLUG)
    assert not gate.passed


def test_voice_gate_flags_needs_review_lessons(storage):
    _save(storage, f"courses/{SLUG}/narration/quality_report.json", {
        "passed": False,
        "lessons": [
            {"lesson_id": "s01e01", "passed": True, "needs_review": False},
            {"lesson_id": "s01e02", "passed": False, "needs_review": True, "failures": ["wer 0.2 > 0.1"]},
        ],
    })
    gate, items = check_voice_fidelity(storage, SLUG)
    assert gate.passed  # flagged lessons are cleared through approvals, not this gate
    assert [i.item for i in items] == ["narration:s01e02"]
    assert "wer" in items[0].reason


def test_voice_gate_fails_on_unexplained_failure(storage):
    _save(storage, f"courses/{SLUG}/narration/quality_report.json", {"passed": False, "lessons": []})
    gate, _ = check_voice_fidelity(storage, SLUG)
    assert not gate.passed


def test_review_items_from_demo_shotlists_and_approvals(storage):
    _save(storage, f"courses/{SLUG}/demos/s01e02/shotlist.json",
          {"review_required": True, "review_reasons": ["command failed"]})
    _save(storage, f"courses/{SLUG}/demos/s01e03/shotlist.json", {"review_required": False})
    items, notes = collect_review_items(storage, SLUG)
    assert [i.item for i in items] == ["demo:s01e02"]
    assert any("topic map unavailable" in n.message for n in notes)  # no research in this fixture
    assert not review_gate(items, notes).passed

    _save(storage, f"courses/{SLUG}/qa/approvals.json",
          {"approved": [{"item": "demo:s01e02", "by": "jane", "at": "2025-01-01T00:00:00Z"}]})
    approved = apply_approvals(items, load_approvals(storage, SLUG))
    assert approved[0].approved and approved[0].approved_by == "jane"
    assert review_gate(approved, notes).passed


def test_malformed_approvals_mean_no_approvals(storage):
    storage.save(f"courses/{SLUG}/qa/approvals.json", b"not json")
    assert load_approvals(storage, SLUG) == {}


def test_run_on_incomplete_course_writes_blocking_report(storage):
    report = asyncio.run(QACritic(storage, brand_kit=None).run(SLUG))
    json_key, md_key = report_keys(SLUG)
    saved = json.loads(storage.read_bytes(json_key))
    assert saved["publish_allowed"] is False
    assert [g["gate"] for g in saved["gates"]] == [
        "coverage", "accuracy", "accessibility", "voice_fidelity", "review"
    ]
    assert not report.gate("coverage").passed
    assert "Publish allowed: no" in storage.read_bytes(md_key).decode()


def test_publish_allowed_when_everything_passes():
    gates = [GateResult(gate=g, passed=True) for g in ("coverage", "accuracy")]
    report = QAReport(slug=SLUG, gates=gates, review_items=[
        ReviewItem(item="demo:s01e01", reason="x", approved=True, approved_by="a")
    ])
    assert blocking_reasons(report) == []


def test_minor_findings_do_not_block_but_blockers_do():
    minor = Finding(gate="coverage", severity="minor", item="x", message="m")
    blocker = Finding(gate="coverage", severity="blocker", item="x", message="b")
    ok = QAReport(slug=SLUG, gates=[GateResult.from_findings("coverage", [minor])])
    bad = QAReport(slug=SLUG, gates=[GateResult.from_findings("coverage", [blocker])])
    assert blocking_reasons(ok) == []
    assert blocking_reasons(bad)


@given(
    gates=st.lists(st.booleans(), max_size=5),
    approvals=st.lists(st.booleans(), max_size=5),
)
def test_property_publish_allowed_iff_all_pass_and_approved(gates, approvals):
    """publish_allowed <=> every gate passed and every review item is approved.

    **Validates: Requirements 2.9, 5.12**
    """
    report = QAReport(
        slug=SLUG,
        gates=[GateResult(gate=f"g{i}", passed=p) for i, p in enumerate(gates)],
        review_items=[ReviewItem(item=f"i{i}", reason="r", approved=a) for i, a in enumerate(approvals)],
    )
    assert (blocking_reasons(report) == []) == (all(gates) and all(approvals))


def test_gate_blocked_by_cost_cap_records_actionable_message(storage, caplog):
    from decimal import Decimal

    from ddi_ai.llm.errors import BudgetExceededError

    def blocked() -> GateResult:
        raise BudgetExceededError(
            "blocked", spent_usd=Decimal("9.94"), estimated_usd=Decimal("0.12"), ceiling_usd=Decimal("10"),
        )

    with caplog.at_level("ERROR", logger="ddi_ai.orchestrator"):
        gate = asyncio.run(QACritic(storage, brand_kit=None)._gate("accuracy", blocked))
    assert not gate.passed
    (finding,) = gate.findings
    assert finding.severity == "blocker"
    assert finding.message == (
        "accuracy review stopped: run cost cap reached ($9.94 of $10.00); resume with --cost-cap <higher>"
    )
    assert any(r.name == "ddi_ai.orchestrator" and r.levelname == "ERROR" and "--cost-cap" in r.getMessage()
               for r in caplog.records)
