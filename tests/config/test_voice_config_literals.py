"""Voice and loudness values come from config/base.yaml, not from code.

Checks the values that Requirement 9.3 sets in ``config/base.yaml``, checks that the
Config_Loader rejects a ``style`` outside 0 to 1, and scans the production modules that
Requirement 9.4 names for literal copies of those values.

The scan parses each file with the ``ast`` module. A numeric literal counts as a match when
its value is a target value and its statement also names a voice or loudness term. The
statement is the innermost one that holds the literal. For a compound statement (``def``,
``if``, ``for`` and so on), only its header counts, not its nested body. Int literals match
only the loudness target -16, so index values such as ``0`` do not match.

The schema file is not scanned. Its field defaults are the one permitted literal (Requirement
9.4 and 10.4).

**Validates: Requirements 9.3, 9.4, 10.4**
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml

from ddi_ai.config.loader import ConfigError, load_config

REPO_ROOT = Path(__file__).resolve().parents[2]
BASE_YAML = REPO_ROOT / "config" / "base.yaml"

EXPECTED_VOICE_SETTINGS = {"stability": 0.5, "similarity_boost": 0.75, "style": 0.0}
EXPECTED_LOUDNESS_TARGET = -16
TARGET_VALUES = (EXPECTED_LOUDNESS_TARGET, *EXPECTED_VOICE_SETTINGS.values())

VOICE_AND_LOUDNESS_TERMS = ("voice", "stabil", "similar", "style", "elevenlabs", "lufs", "loudnorm", "loudness")

# Production modules scanned for literal copies of the voice and loudness values.
SCANNED_FILES: tuple[str, ...] = (
    "ddi_ai/orchestrator/phases.py",  # Narration_Stage (VoiceHandler) and the Video_Stage handler
    "ddi_ai/video_pipeline/__init__.py",
    "ddi_ai/video_pipeline/animation.py",
    "ddi_ai/video_pipeline/captions.py",
    "ddi_ai/video_pipeline/compositor.py",
    "ddi_ai/video_pipeline/demo_render.py",
    "ddi_ai/video_pipeline/ffmpeg.py",
    "ddi_ai/video_pipeline/icons.py",
    "ddi_ai/video_pipeline/slides.py",
    "ddi_ai/voice_engine/providers/elevenlabs.py",
    "ddi_ai/voice_engine/preprocessing.py",
)


def _is_target(value: float, is_int: bool) -> bool:
    if is_int:
        return value == EXPECTED_LOUDNESS_TARGET
    return any(value == target for target in TARGET_VALUES)


def _enclosing_statement(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.stmt:
    current = node
    while not isinstance(current, ast.stmt):
        current = parents[current]
    return current


def _statement_terms(stmt: ast.stmt) -> list[str]:
    """Names, keyword names, arg names and string constants in the statement's own expressions."""
    terms: list[str] = []
    for child in ast.iter_child_nodes(stmt):
        if isinstance(child, (ast.stmt, ast.excepthandler, ast.match_case)):
            continue
        for node in ast.walk(child):
            if isinstance(node, ast.Name):
                terms.append(node.id)
            elif isinstance(node, ast.Attribute):
                terms.append(node.attr)
            elif isinstance(node, ast.arg):
                terms.append(node.arg)
            elif isinstance(node, ast.keyword) and node.arg:
                terms.append(node.arg)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                terms.append(node.value)
    return terms


def _names_voice_or_loudness(stmt: ast.stmt) -> bool:
    return any(term in name.lower() for name in _statement_terms(stmt) for term in VOICE_AND_LOUDNESS_TERMS)


def _literal_context_terms(node: ast.Constant, parents: dict[ast.AST, ast.AST]) -> list[str]:
    """Return names associated with this literal, not names from sibling call arguments."""
    current: ast.AST | None = parents.get(node)
    while current is not None:
        if isinstance(current, ast.keyword):
            return [current.arg or ""]
        if isinstance(current, ast.Dict):
            for key, value in zip(current.keys, current.values, strict=False):
                if key is not None and (value is node or node in ast.walk(value)):
                    return [key.value] if isinstance(key, ast.Constant) and isinstance(key.value, str) else []
        if isinstance(current, (ast.Assign, ast.AnnAssign)):
            targets = current.targets if isinstance(current, ast.Assign) else [current.target]
            return [target.id for target in targets if isinstance(target, ast.Name)]
        if isinstance(current, ast.stmt):
            return _statement_terms(current)
        current = parents.get(current)
    return []


def find_literal_copies(source: str, filename: str) -> list[str]:
    """``file:line: text`` for each numeric literal equal to a voice or loudness value near a voice or loudness name."""
    tree = ast.parse(source, filename=filename)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    lines = source.splitlines()
    findings: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or isinstance(node.value, bool):
            continue
        if not isinstance(node.value, (int, float)):
            continue
        value = node.value
        parent = parents.get(node)
        if isinstance(parent, ast.UnaryOp) and isinstance(parent.op, ast.USub):
            value = -value
        if not _is_target(value, isinstance(node.value, int)):
            continue
        if any(
            term in name.lower()
            for name in _literal_context_terms(node, parents)
            for term in VOICE_AND_LOUDNESS_TERMS
        ):
            findings.append(f"{filename}:{node.lineno}: {lines[node.lineno - 1].strip()}")
    return findings


@pytest.fixture(scope="module")
def base_config() -> dict:
    return yaml.safe_load(BASE_YAML.read_text(encoding="utf-8"))


def test_base_yaml_sets_elevenlabs_voice_settings(base_config: dict) -> None:
    elevenlabs = base_config["voice"]["elevenlabs"]
    for key, expected in EXPECTED_VOICE_SETTINGS.items():
        assert elevenlabs[key] == expected, f"voice.elevenlabs.{key}"


def test_base_yaml_sets_loudness_targets(base_config: dict) -> None:
    assert base_config["voice"]["quality"]["target_lufs"] == EXPECTED_LOUDNESS_TARGET
    assert base_config["video"]["audio"]["target_lufs"] == EXPECTED_LOUDNESS_TARGET


@pytest.mark.parametrize("style", [-0.1, 1.5])
def test_style_outside_unit_interval_is_rejected(style: float) -> None:
    with pytest.raises(ConfigError):
        load_config("test", env={}, overrides={"voice": {"elevenlabs": {"style": style}}})


def test_scanner_flags_only_target_values_beside_voice_or_loudness_names() -> None:
    source = (
        'voice_settings = {"stability": 0.5}\n'
        "loudnorm_target = -16\n"
        "def speak(style: float = 0.0):\n"
        "    return range(0)\n"
        "stability = 0.25\n"
    )
    findings = find_literal_copies(source, "sample.py")
    assert [finding.split(":")[1] for finding in findings] == ["1", "2", "3"]


@pytest.mark.parametrize("relative", SCANNED_FILES)
def test_no_literal_copy_of_voice_or_loudness_value(relative: str) -> None:
    path = REPO_ROOT / relative
    assert path.is_file(), f"scanned file is missing: {relative}"
    findings = find_literal_copies(path.read_text(encoding="utf-8"), relative)
    assert not findings, "literal copies of voice or loudness values:\n" + "\n".join(findings)
