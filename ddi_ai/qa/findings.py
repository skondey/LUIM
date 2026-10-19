"""Shared result types for the VERIFY-phase quality gates (Req 2.9).

Every QA module (coverage, accuracy, accessibility, the QA Critic) reports a
:class:`GateResult` made of :class:`Finding` items. A gate passes when it has
no blocker or major findings; minor findings are advisory.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Severity = Literal["blocker", "major", "minor"]
FAILING_SEVERITIES: frozenset[str] = frozenset({"blocker", "major"})


class Finding(BaseModel):
    gate: str
    severity: Severity
    item: str  # lesson id, storage key, outcome id, ...
    message: str


class GateResult(BaseModel):
    gate: str
    passed: bool
    findings: list[Finding] = Field(default_factory=list)

    @classmethod
    def from_findings(cls, gate: str, findings: list[Finding]) -> GateResult:
        return cls(gate=gate, passed=not any(f.severity in FAILING_SEVERITIES for f in findings), findings=findings)

    def by_severity(self, severity: Severity) -> list[Finding]:
        return [f for f in self.findings if f.severity == severity]


__all__ = ["FAILING_SEVERITIES", "Finding", "GateResult", "Severity"]
