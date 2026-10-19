"""Closed vocabularies shared by research, curriculum and assessment.

* :data:`PracticeModality`: how a learner practices a subject on the platform
  (sandbox, simulation, case analysis, ...). ``"none"`` means no hands-on
  practice can be delivered online.
* :data:`DemoKind`: how a lesson demonstrates something.

Values are only ever added, never removed or renamed, so stored documents keep
loading. This module has no project imports so any layer can depend on it.
"""

from __future__ import annotations

from typing import Literal, get_args

PracticeModality = Literal[
    "none",
    "terminal_sandbox",
    "code_sandbox",
    "spreadsheet_task",
    "document_task",
    "simulation",
    "scenario_chat",
    "case_analysis",
    "problem_set",
    "lab_simulation",
    "design_task",
    "quiz_only",
]
PRACTICE_MODALITIES: tuple[str, ...] = get_args(PracticeModality)

DemoKind = Literal["none", "slides", "animation", "worked_example", "screen_capture", "generated_video"]
DEMO_KINDS: tuple[str, ...] = get_args(DemoKind)

__all__ = ["DEMO_KINDS", "PRACTICE_MODALITIES", "DemoKind", "PracticeModality"]
