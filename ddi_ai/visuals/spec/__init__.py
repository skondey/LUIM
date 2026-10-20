"""Diagram_Spec DSL: model, parser and canonical printer (task 17.4; Req 31.1-31.3)."""

from ddi_ai.visuals.spec.model import (
    ARROWS,
    STEP_ACTIONS,
    VISUAL_TYPES,
    BuildStep,
    Category,
    CodeBlock,
    Connection,
    DiagramModel,
    DiagramSpecError,
    Element,
    SpecIssue,
    equivalent,
    is_ident,
)
from ddi_ai.visuals.spec.parser import parse
from ddi_ai.visuals.spec.printer import print_spec

__all__ = [
    "ARROWS",
    "STEP_ACTIONS",
    "VISUAL_TYPES",
    "BuildStep",
    "Category",
    "CodeBlock",
    "Connection",
    "DiagramModel",
    "DiagramSpecError",
    "Element",
    "SpecIssue",
    "equivalent",
    "is_ident",
    "parse",
    "print_spec",
]
