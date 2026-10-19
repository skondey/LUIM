"""Unit tests for interactive widget specs (task 22.2; Req 5.10). Fake LLM, no network."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from ddi_ai.assessment.models import RubricCriterion
from ddi_ai.config.loader import load_config
from ddi_ai.interactive.widget_specs import (
    SCHEMA_ID,
    Accessibility,
    Blank,
    BriefField,
    CaseBriefWidget,
    CodeEditorWidget,
    DocumentEditorWidget,
    DragDropWidget,
    DragItem,
    FillInBlankWidget,
    LessonWidgets,
    Persona,
    ProblemWidget,
    ScenarioChatWidget,
    TerminalEmulatorWidget,
    WidgetDesigner,
    export_schema,
    load_widgets,
    main,
    plan_widget_types,
    widgets_json_schema,
)
from ddi_ai.llm import LLMClient
from ddi_ai.models.course import DemoPlan, Lesson, PracticePlan
from ddi_ai.storage.files import LocalFileStorage

KEYS_ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef", "OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}
A11Y = Accessibility(aria_label="Widget", keyboard_alternative="Use the Move up / Move down buttons.")
RUBRIC = [RubricCriterion(criterion="States the issue"), RubricCriterion(criterion="Applies the rule")]


class FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        text = self.reply(kwargs) if callable(self.reply) else self.reply
        return {
            "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }


async def _no_sleep(_delay: float) -> None:
    return None


def make_llm(reply) -> tuple[LLMClient, FakeLLM]:
    fake = FakeLLM(reply)
    return LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep), fake


def lesson(modality: str, **practice) -> Lesson:
    return Lesson(
        id="s01e02",
        title="Run your first container",
        type="hands-on",
        practical=modality not in ("none", "quiz_only"),
        duration_minutes=10,
        learning_outcome_ids=["lo-01"],
        demo=DemoPlan(kind="slides", steps=["Pull the image", "Run the container", "Read the output"]),
        practice=PracticePlan(modality=modality, **practice),
    )


TERMINAL = lesson("terminal_sandbox", task="Run hello-world and list containers.", auto_validatable=True,
                  validator_hint="a container from hello-world exited with code 0")
CASE = lesson("case_analysis", task="Decide whether a contract formed.", rubric=["Finds the issue", "Applies the rule"])
SCRIPT = {
    "sections": [
        {"section": "demo", "narration": "We run it.", "samples": [
            {"kind": "terminal", "language": "bash", "code": "$ docker run hello-world\n$ docker ps -a",
             "commands": ["docker run hello-world", "docker ps -a"]}]},
    ]
}


def one_of_each() -> LessonWidgets:
    base = {"lesson_id": "s01e02", "instructions": "Do it.", "accessibility": A11Y, "learning_outcome_ids": ["lo-01"]}
    widgets = [
        CodeEditorWidget(id="w1", title="Code", language="python", starter_code="def f():\n    pass", **base),
        FillInBlankWidget(id="w2", title="Blank", text="docker [[b1]] hello-world",
                          blanks=[Blank(id="b1", answers=["run"])], **base),
        DragDropWidget(id="w3", title="Order", mode="order", items=[DragItem(id="i2", text="B"),
                       DragItem(id="i1", text="A")], correct_order=["i1", "i2"], **base),
        DragDropWidget(id="w3b", title="Match", mode="match", items=[DragItem(id="i1", text="image"),
                       DragItem(id="i2", text="container")], targets=[{"id": "t1", "label": "template"},
                       {"id": "t2", "label": "running instance"}], matches={"i1": "t1", "i2": "t2"}, **base),
        TerminalEmulatorWidget(id="w4", title="Shell", sandbox_lesson_id="s01e02",
                               sandbox_spec_key="courses/docker/sandboxes/s01e02.json", **base),
        CaseBriefWidget(id="w5", title="Brief", case_title="A v B (fictional)", facts="Facts.",
                        brief_fields=[BriefField(id="issue", label="Issue"), BriefField(id="rule", label="Rule")],
                        rubric=RUBRIC, **base),
        ScenarioChatWidget(id="w6", title="Chat", persona=Persona(name="Sam", role="client"), opening_line="Hi",
                           learner_goals=["Find the facts"], rubric=RUBRIC, **base),
        ProblemWidget(id="w7", title="Problem", statement="2+2?", answer=4, tolerance=0.01, unit="apples", **base),
        DocumentEditorWidget(id="w8", title="Doc", required_headings=["Summary"], min_words=50, rubric=RUBRIC, **base),
    ]
    return LessonWidgets(course_slug="docker", lesson_id="s01e02", practice_modality="terminal_sandbox", widgets=widgets)


# ----------------------------------------------------------------- models


def test_every_widget_type_round_trips_through_json() -> None:
    doc = one_of_each()
    again = LessonWidgets.from_json(doc.to_json())
    assert again == doc
    assert [type(w).__name__ for w in again.widgets] == [type(w).__name__ for w in doc.widgets]
    assert {w.type for w in again.widgets} == {
        "code_editor", "fill_in_blank", "drag_drop", "terminal_emulator", "case_brief", "scenario_chat",
        "problem", "document_editor",
    }


def test_widget_rules() -> None:
    base = {"lesson_id": "s01e02", "instructions": "Do it.", "title": "T"}
    with pytest.raises(ValidationError, match="keyboard alternative"):
        DragDropWidget(id="w", mode="order", items=[DragItem(id="a", text="A"), DragItem(id="b", text="B")],
                       correct_order=["a", "b"], accessibility=Accessibility(aria_label="x"), **base)
    with pytest.raises(ValidationError, match="do not match"):
        FillInBlankWidget(id="w", text="no placeholder", blanks=[Blank(id="b1", answers=["x"])], accessibility=A11Y,
                          **base)
    problem = ProblemWidget(id="p", statement="?", answer=200, tolerance=0.05, relative=True, accessibility=A11Y, **base)
    assert problem.check(209.9) and not problem.check(211) and not problem.check(float("nan"))
    fill = FillInBlankWidget(id="w", text="a [[b1]]", blanks=[Blank(id="b1", answers=["Run"])], accessibility=A11Y,
                             **base)
    assert fill.check({"b1": " run "}) == {"b1": True}


def test_schema_export(tmp_path) -> None:
    schema = widgets_json_schema()
    assert schema["$id"] == SCHEMA_ID and schema["title"] == "LessonWidgets"
    for name in ("CodeEditorWidget", "FillInBlankWidget", "DragDropWidget", "TerminalEmulatorWidget",
                 "CaseBriefWidget", "ScenarioChatWidget", "ProblemWidget", "DocumentEditorWidget", "Accessibility"):
        assert name in schema["$defs"]
    path = export_schema(tmp_path / "schema" / "widgets.schema.json")
    assert json.loads(path.read_text(encoding="utf-8")) == schema
    assert main(["--export-schema", "--out", str(tmp_path / "cli.json")]) == 0
    assert json.loads((tmp_path / "cli.json").read_text(encoding="utf-8")) == schema
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(json.loads(one_of_each().to_json()), schema)


# ---------------------------------------------------------------- mapping


def test_plan_widget_types_is_deterministic() -> None:
    assert plan_widget_types(TERMINAL, SCRIPT) == ["terminal_emulator", "fill_in_blank", "drag_drop"]
    assert plan_widget_types(TERMINAL, None) == ["terminal_emulator", "drag_drop"]  # no samples -> no fill-in
    assert plan_widget_types(CASE, None) == ["case_brief"]
    assert plan_widget_types(lesson("problem_set"), None) == ["problem"]


async def test_terminal_lesson_widgets_without_llm(tmp_path) -> None:
    storage = LocalFileStorage(tmp_path)
    result = await WidgetDesigner(None).build(TERMINAL, course_slug="docker", script=SCRIPT, storage=storage)
    doc = result.widgets
    by_type = {w.type: w for w in doc.widgets}
    term = by_type["terminal_emulator"]
    assert term.sandbox_lesson_id == "s01e02" and term.sandbox_spec_key == "courses/docker/sandboxes/s01e02.json"
    assert term.suggested_commands == ["docker run hello-world", "docker ps -a"]
    fill = by_type["fill_in_blank"]
    assert fill.text == "$ docker run [[b1]]\n$ docker ps -a" and fill.blanks[0].answers == ["hello-world"]
    order = by_type["drag_drop"]
    assert [i.id for i in order.items] != order.correct_order and order.accessibility.keyboard_alternative
    assert not result.llm_used and result.storage_key == "courses/docker/widgets/s01e02.json"
    assert load_widgets(storage, "docker", "s01e02") == doc


async def test_llm_fills_case_brief_and_problem_is_never_invented() -> None:
    reply = json.dumps({"case_brief": {
        "case_title": "Rivera v. Lin (fictional)", "facts": "Rivera offered a bike; Lin added a term.",
        "brief_fields": [{"label": "Issue"}, {"label": "Rule"}, {"label": "Conclusion"}],
        "rubric": [{"criterion": "Spots the counter-offer", "keywords": ["counter-offer"]},
                   {"criterion": "Concludes no contract", "keywords": ["no contract"]}]}})
    llm, fake = make_llm(reply)
    result = await WidgetDesigner(llm).build(CASE, course_slug="contract-law", course_title="Contract Law")
    brief = result.widgets.widgets[0]
    assert brief.type == "case_brief" and brief.source == "llm" and len(brief.brief_fields) == 3
    assert brief.rubric[0].learning_outcome_id == "lo-01" and len(fake.calls) == 1

    fallback = await WidgetDesigner(None).build(CASE, course_slug="contract-law")
    assert fallback.widgets.widgets[0].source == "fallback"
    assert [c.criterion for c in fallback.widgets.widgets[0].rubric] == ["Finds the issue", "Applies the rule"]

    problem = await WidgetDesigner(None).build(lesson("problem_set"), course_slug="maths")
    assert problem.widgets.widgets == [] and any("no problem widget" in w for w in problem.warnings)


# ------------------------------------------------------------ reuse on resume

CASE_REPLY = json.dumps({"case_brief": {
    "case_title": "Rivera v. Lin (fictional)", "facts": "Rivera offered a bike; Lin added a term.",
    "brief_fields": [{"label": "Issue"}, {"label": "Rule"}],
    "rubric": [{"criterion": "Spots the counter-offer", "keywords": ["counter-offer"]},
               {"criterion": "Concludes no contract", "keywords": ["no contract"]}]}})
CASE_SCRIPT = {"sections": [{"section": "concept", "narration": "An offer must be accepted unchanged.", "samples": []}]}


async def test_unchanged_lesson_reuses_saved_widgets(tmp_path) -> None:
    storage = LocalFileStorage(tmp_path)
    llm, fake = make_llm(CASE_REPLY)
    designer = WidgetDesigner(llm)
    first = await designer.build(CASE, course_slug="contract-law", script=CASE_SCRIPT, storage=storage)
    assert first.llm_used and len(fake.calls) == 1

    again = await designer.build(CASE, course_slug="contract-law", script=CASE_SCRIPT, storage=storage)
    assert len(fake.calls) == 1  # hit: no LLM call
    assert again.reused and again.widgets == first.widgets


async def test_changed_script_or_force_rebuilds_widgets(tmp_path) -> None:
    storage = LocalFileStorage(tmp_path)
    llm, fake = make_llm(CASE_REPLY)
    designer = WidgetDesigner(llm)
    await designer.build(CASE, course_slug="contract-law", script=CASE_SCRIPT, storage=storage)

    changed = {"sections": [{"section": "concept", "narration": "Revised narration.", "samples": []}]}
    assert not (await designer.build(CASE, course_slug="contract-law", script=changed, storage=storage)).reused
    assert len(fake.calls) == 2  # changed script: miss
    forced = await designer.build(CASE, course_slug="contract-law", script=changed, storage=storage, force=True)
    assert not forced.reused and len(fake.calls) == 3  # force: miss


async def test_failed_widget_draft_is_not_reused(tmp_path) -> None:
    storage = LocalFileStorage(tmp_path)
    bad, _ = make_llm("not json at all")
    first = await WidgetDesigner(bad).build(CASE, course_slug="contract-law", script=CASE_SCRIPT, storage=storage)
    assert not first.llm_used
    good, fake = make_llm(CASE_REPLY)
    again = await WidgetDesigner(good).build(CASE, course_slug="contract-law", script=CASE_SCRIPT, storage=storage)
    assert not again.reused and again.llm_used and len(fake.calls) == 1
