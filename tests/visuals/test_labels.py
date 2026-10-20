"""Unit tests for label grounding (task 17.16; Req 31.10, 31.11)."""

from __future__ import annotations

import pytest

from ddi_ai.visuals.labels import (
    LabelMismatch,
    LabelSite,
    check_labels,
    diagram_labels,
    format_timestamp,
    label_matches,
    normalise,
)
from ddi_ai.visuals.spec import BuildStep, Category, Connection, DiagramModel, Element

NARRATION = "Docker builds an image from a Dockerfile, then the container runs it."


# ---------------------------------------------------------------- normalise


def test_normalise_strips_case_punctuation_and_whitespace() -> None:
    assert normalise("  Docker-Compose:\tUp! ") == "dockercomposeup"


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Straße", "STRASSE"),  # full case folding: ß -> ss
        ("ΣΑΣ", "σας"),  # final sigma folds like sigma
        ("ﬁle", "FILE"),  # compatibility ligature
        ("café", "cafe\u0301"),  # composed vs decomposed
        ("\u212a8s", "k8s"),  # KELVIN SIGN folds to k
    ],
)
def test_normalise_unicode_casefold(a: str, b: str) -> None:
    assert normalise(a) == normalise(b)


def test_normalise_keeps_symbols() -> None:
    assert normalise("C++") == "c++"
    assert not label_matches("C++", ["C is a language"])


def test_normalise_rejects_non_str() -> None:
    with pytest.raises(TypeError):
        normalise(None)  # type: ignore[arg-type]


# ---------------------------------------------------------------- label_matches


def test_label_cut_from_source_matches_across_punctuation_and_case() -> None:
    assert label_matches("dockerfile then the", [NARRATION])
    assert label_matches("IMAGE", [NARRATION])


def test_label_spanning_word_boundary_matches_contiguously() -> None:
    # Whitespace is removed, so "animage" is contiguous in the normalised source.
    assert label_matches("an-image", [NARRATION])


def test_label_with_absent_token_does_not_match() -> None:
    assert not label_matches("Kubernetes", [NARRATION])
    assert not label_matches("image runs", [NARRATION])  # words present but not contiguous


def test_any_source_is_enough() -> None:
    assert label_matches("port 8080", [NARRATION, "docker run -p 8080:80 nginx", "Port 8080 is open."])


@pytest.mark.parametrize("label", ["", "   ", "...", "—", "(!)"])
def test_empty_or_punctuation_only_label_matches_iff_any_source(label: str) -> None:
    assert normalise(label) == ""
    assert label_matches(label, [NARRATION])
    assert label_matches(label, [""])
    assert not label_matches(label, [])


def test_no_sources_never_match() -> None:
    assert not label_matches("Docker", [])


# ---------------------------------------------------------------- timestamps


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, "00:00.0"),
        (0.05, "00:00.1"),  # half up, not banker's
        (0.25, "00:00.3"),
        (5.04, "00:05.0"),
        (59.94, "00:59.9"),
        (59.95, "01:00.0"),  # rounding carries into the minute
        (125.06, "02:05.1"),
        (3599.95, "60:00.0"),
        (6000, "100:00.0"),
    ],
)
def test_format_timestamp(seconds: float, expected: str) -> None:
    assert format_timestamp(seconds) == expected


@pytest.mark.parametrize("bad", [-0.1, float("nan"), float("inf"), True, "1.0", None])
def test_format_timestamp_rejects_bad_input(bad: object) -> None:
    with pytest.raises(ValueError):
        format_timestamp(bad)  # type: ignore[arg-type]


# ---------------------------------------------------------------- records


def _model() -> DiagramModel:
    return DiagramModel(
        visual_type="architecture",
        visual_id="v1",
        title="Build and run",
        categories=(Category("tool", "Tool"),),
        elements=(Element("docker", "tool", "Docker"), Element("k8s", "tool", "Kubernetes")),
        connections=(Connection("docker", "->", "k8s", "deploys to"), Connection("k8s", "--", "docker")),
        steps=(
            BuildStep("show", "docker", "s1.b1", 0),
            BuildStep("show", "k8s", "s1.b2", 3),
        ),
    )


def test_diagram_labels_anchor_each_label_where_it_first_appears() -> None:
    sites = diagram_labels(_model())
    assert sites == [
        LabelSite("Build and run", "title", None, "s1.b1", 0),
        LabelSite("Tool", "category", "tool", "s1.b1", 0),
        LabelSite("Docker", "element", "docker", "s1.b1", 0),
        LabelSite("Kubernetes", "element", "k8s", "s1.b2", 3),
        LabelSite("deploys to", "connection", "docker->k8s", "s1.b2", 3),  # unlabelled edge skipped
    ]


def test_diagram_labels_without_steps_have_no_anchor() -> None:
    model = DiagramModel(visual_type="flow", visual_id="v2", elements=(Element("a", "c", "A"),))
    assert diagram_labels(model) == [LabelSite("A", "element", "a", None, None)]


def test_check_labels_reports_visual_beat_and_timestamp() -> None:
    sources = [NARRATION, "Build and run: a Tool tour", "docker push registry"]
    clock = {("s1.b1", 0): 1.0, ("s1.b2", 3): 59.95}
    mismatches = check_labels("v1", diagram_labels(_model()), sources, lambda b, w: clock[(b, w)])
    assert mismatches == [
        LabelMismatch("Kubernetes", "v1", "s1.b2", 59.95),
        LabelMismatch("deploys to", "v1", "s1.b2", 59.95),
    ]
    first = mismatches[0]
    assert first.timestamp == "01:00.0"
    assert first.to_dict() == {"label": "Kubernetes", "visual_id": "v1", "beat_id": "s1.b2", "timestamp": "01:00.0"}
    assert "v1" in first.message and "s1.b2" in first.message and "01:00.0" in first.message


def test_check_labels_without_clock_has_no_timestamp() -> None:
    [m] = check_labels("v9", [LabelSite("Nope", "element", "x", "s2.b1", 0)], [NARRATION])
    assert m.at_s is None and m.timestamp is None
    assert "--:--.-" in m.message
