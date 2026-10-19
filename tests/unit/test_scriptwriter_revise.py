"""Unit tests for Scriptwriter.revise: rewrite only the shots flagged by the accuracy review. Fake LLM, no network."""

from __future__ import annotations

import json
from decimal import Decimal

from ddi_ai.agents.scriptwriter import (
    LessonScriptDocument,
    ResearchSnippet,
    ScriptCitation,
    ScriptSample,
    ScriptSection,
    group_findings,
    word_bounds,
)
from ddi_ai.qa.findings import Finding
from tests.unit.test_scriptwriter import make_writer

LESSON = "s03e02"
ORIGINAL_2 = "Docker images are always smaller than ten megabytes according to the documentation."
ORIGINAL_3 = "Run docker ps to list the containers that are currently running on this machine."
FIXED_2 = "Docker images vary in size; a small base image keeps them compact."  # 11 words (bounds 9-15)


def section(i: int, name: str, narration: str, *, samples=()) -> ScriptSection:
    return ScriptSection(
        id=f"shot_{i:02d}", section=name, shot="slide", start_seconds=(i - 1) * 5.0, end_seconds=i * 5.0,
        narration=narration, word_count=len(narration.split()), samples=list(samples), citations=["S1"],
    )


def make_doc(**overrides) -> LessonScriptDocument:
    sample = ScriptSample(kind="terminal", language="bash", code="$ docker ps", commands=["docker ps"])
    data = dict(
        course_slug="docker", course_title="Docker", lesson_id=LESSON, lesson_title="Images", lesson_type="concept",
        template="hands_on.md", domain="software", technical=True, physical_skill=False, words_per_minute=150,
        planned_seconds=20, estimated_seconds=20.0,
        sections=[
            section(1, "title_card", "Images."),
            section(2, "concept", ORIGINAL_2),
            section(3, "demo", ORIGINAL_3, samples=[sample]),
            section(4, "summary", "That is how images work in practice."),
        ],
        citations=[ScriptCitation(id="S1", title="Docker docs", url="https://docs.docker.com/")],
    )
    data.update(overrides)
    return LessonScriptDocument(**data)


def finding(shot: str, kind: str = "factual_error", quote: str = "always smaller than ten megabytes") -> Finding:
    return Finding(
        gate="accuracy", severity="major", item=f"{LESSON}/{shot}",
        message=f'{kind}: "{quote}" - image sizes vary widely',
    )


def reply(*shots: dict) -> str:
    return json.dumps({"shots": list(shots)})


SNIPPETS = [ResearchSnippet("concept:images", "concept", "Image size depends on the base image.", ("S1",))]


async def test_flagged_shot_rewritten_unflagged_untouched() -> None:
    writer, fake = make_writer(reply({"shot_id": "shot_02", "narration": FIXED_2, "on_screen_text": "Image sizes vary"}))
    doc = make_doc()
    result = await writer.revise(doc, [finding("shot_02")], SNIPPETS)

    assert result.revised_shot_ids == ["shot_02"] and result.kept_original == {}
    new = {s.id: s for s in result.document.sections}
    assert new["shot_02"].narration == FIXED_2
    assert new["shot_02"].word_count == len(FIXED_2.split())
    assert result.revisions[0].on_screen_text == "Image sizes vary"
    assert result.revisions[0].issues[0].kind == "factual_error"
    # timing, ids, ordering and unflagged shots are unchanged
    for before, after in zip(doc.sections, result.document.sections):
        assert (before.id, before.start_seconds, before.end_seconds, before.samples) == (
            after.id, after.start_seconds, after.end_seconds, after.samples
        )
        if before.id != "shot_02":
            assert before == after
    assert result.document.revision == 1
    assert result.cost_usd > 0 and len(fake.calls) == 1

    # only the flagged shot, its issue and the research go to the model
    prompt = fake.calls[0]["messages"][-1]["content"]
    assert ORIGINAL_2 in prompt and "image sizes vary widely" in prompt
    assert "Image size depends on the base image." in prompt and "https://docs.docker.com/" in prompt
    assert ORIGINAL_3 not in prompt


async def test_input_document_not_mutated() -> None:
    writer, _ = make_writer(reply({"shot_id": "shot_02", "narration": FIXED_2}))
    doc = make_doc()
    snapshot = doc.model_dump()
    result = await writer.revise(doc, [finding("shot_02")], SNIPPETS)
    assert doc.model_dump() == snapshot and doc.revision == 0
    assert result.document is not doc


async def test_unknown_shot_id_ignored() -> None:
    writer, _ = make_writer(reply(
        {"shot_id": "shot_03", "narration": "Run docker ps to show every running container on this host now."},
        {"shot_id": "shot_99", "narration": FIXED_2},
        {"shot_id": "shot_02", "narration": FIXED_2},
    ))
    doc = make_doc()
    result = await writer.revise(doc, [finding("shot_02")], SNIPPETS)
    assert result.revised_shot_ids == ["shot_02"]
    assert result.document.sections[2] == doc.sections[2]  # shot_03 was not flagged


async def test_invalid_json_keeps_all_originals() -> None:
    writer, fake = make_writer("not json at all")
    doc = make_doc()
    findings = [finding("shot_02"), finding("shot_03", "unsupported_claim", "currently running")]
    result = await writer.revise(doc, findings, SNIPPETS)
    assert len(fake.calls) == 2  # one repair attempt by the client
    assert result.reason == "invalid_json" and result.revisions == []
    assert result.kept_original == {"shot_02": "invalid_json", "shot_03": "invalid_json"}
    assert result.document == doc and result.document.revision == 0


async def test_empty_or_out_of_bounds_narration_keeps_original() -> None:
    writer, _ = make_writer(reply(
        {"shot_id": "shot_02", "narration": "   "},
        {"shot_id": "shot_03", "narration": "Too short."},
    ))
    doc = make_doc()
    result = await writer.revise(doc, [finding("shot_02"), finding("shot_03", quote="currently running")], [])
    assert result.revisions == []
    assert result.kept_original["shot_02"] == "empty narration"
    assert result.kept_original["shot_03"].startswith("length")
    assert result.document == doc and result.document.revision == 0


async def test_missing_shot_reported() -> None:
    writer, _ = make_writer(reply({"shot_id": "shot_02", "narration": FIXED_2}))
    result = await writer.revise(make_doc(), [finding("shot_02"), finding("shot_03", quote="currently running")], [])
    assert result.revised_shot_ids == ["shot_02"]
    assert result.kept_original == {"shot_03": "missing from reply"}


async def test_code_stripped_when_original_had_none() -> None:
    narration = "Docker images vary in size ```docker images``` so pick a small base image to keep pulls quick."
    writer, _ = make_writer(reply({"shot_id": "shot_02", "narration": narration}))
    result = await writer.revise(make_doc(), [finding("shot_02")], [])
    assert "```" not in result.document.sections[1].narration


async def test_budget_too_low_returns_unchanged() -> None:
    writer, fake = make_writer(reply({"shot_id": "shot_02", "narration": FIXED_2}))
    doc = make_doc()
    result = await writer.revise(doc, [finding("shot_02")], SNIPPETS, max_cost_usd=Decimal("0.000001"))
    assert fake.calls == []
    assert result.reason == "budget" and result.kept_original == {"shot_02": "budget"}
    assert result.document == doc and result.cost_usd == 0


async def test_no_findings_for_lesson_makes_no_call() -> None:
    writer, fake = make_writer(reply())
    other = Finding(gate="accuracy", severity="major", item="s09e09/shot_02", message='factual_error: "x" - y')
    deterministic = Finding(gate="accuracy", severity="major", item=f"{LESSON}/shot_02", message="citation 'S9' is unknown")
    result = await writer.revise(make_doc(), [other, deterministic], [])
    assert fake.calls == [] and result.reason == "no_findings"


async def test_revision_increments_again() -> None:
    writer, _ = make_writer(reply({"shot_id": "shot_02", "narration": FIXED_2}))
    result = await writer.revise(make_doc(revision=2), [finding("shot_02")], ["Image size depends on the base image."])
    assert result.document.revision == 3


def test_old_json_without_revision_loads_as_zero() -> None:
    data = make_doc().to_dict()
    data.pop("revision")
    doc = LessonScriptDocument.from_json(json.dumps(data))
    assert doc.revision == 0
    assert LessonScriptDocument.from_json(doc.to_json()) == doc


def test_group_findings_maps_section_names_and_word_bounds() -> None:
    grouped = group_findings(make_doc(), [finding("concept"), finding("shot_02")])
    assert list(grouped) == ["shot_02"] and len(grouped["shot_02"]) == 1  # same issue deduplicated
    assert word_bounds("one two three four five six seven eight nine ten") == (8, 12)
