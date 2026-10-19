"""SPEC phase in the orchestrator (task 7.3, Req 2.6 / 2.7).

Fake research handler and fake architect: no network, LLM, Redis or database.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from ddi_ai.agents.curriculum_architect import ArchitectError, ArchitectResult
from ddi_ai.agents.research_models import TopicMap
from ddi_ai.config.loader import load_config
from ddi_ai.curriculum.engine import CurriculumConstraints, CurriculumEngine
from ddi_ai.orchestrator.agent import OrchestratorAgent, PhaseContext, main
from ddi_ai.orchestrator.phases import CostCapExceededError, CurriculumSpecHandler, SpecPhaseError
from ddi_ai.storage.files import LocalFileStorage

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"
SPEC_KEYS = [
    "courses/docker/spec/requirements.md",
    "courses/docker/spec/design.md",
    "courses/docker/spec/tasks.md",
    "courses/docker/spec/course.json",
]


@pytest.fixture(scope="module")
def config():
    return load_config("test", env={})


@pytest.fixture(scope="module")
def docker_map() -> TopicMap:
    return TopicMap.from_json(FIXTURE.read_bytes())


@pytest.fixture
def storage(tmp_path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path)


def fake_research(topic_map: TopicMap):
    def handler(ctx: PhaseContext) -> None:
        ctx.state["understand"] = {
            "placeholder": False,
            "program_name": ctx.run.program_name,
            "topic_map": topic_map.to_dict(),
        }

    return handler


class FakeArchitect:
    def __init__(self, *, cost: str = "0.05", error: Exception | None = None) -> None:
        self.cost = Decimal(cost)
        self.error = error
        self.constraints: list[CurriculumConstraints | None] = []

    async def design(self, topic_map, constraints=None, *, research_more=None):
        self.constraints.append(constraints)
        if self.error is not None:
            raise self.error
        plan = CurriculumEngine().generate_curriculum(topic_map, constraints)
        return ArchitectResult(
            plan=plan,
            changes=["season 1 retitled"],
            warnings=["s02e01: no sandbox available"],
            cost_usd=self.cost,
            tokens=900,
            draft_applied=True,
        )


def agent_for(config, docker_map, spec_handler, **kwargs) -> OrchestratorAgent:
    return OrchestratorAgent(
        config, handlers={"understand": fake_research(docker_map), "spec": spec_handler}, **kwargs
    )


def test_engine_only_spec_in_plan_only_mode(config, docker_map, storage):
    handler = CurriculumSpecHandler(storage_factory=lambda: storage)
    result = agent_for(config, docker_map, handler).generate_course("Docker", mode="plan-only")
    assert result.run.status == "completed", result.run.error

    spec = result.state["spec"]
    assert spec["placeholder"] is False
    assert spec["course_slug"] == "docker"
    assert spec["documents"] == SPEC_KEYS
    assert all(storage.exists(k) for k in SPEC_KEYS)
    assert spec["outline"]["seasons"][0]["lessons"][0] == "s01e01"
    assert spec["lesson_count"] == sum(len(s["lessons"]) for s in spec["outline"]["seasons"])
    assert spec["total_minutes"] > 0 and spec["cost_usd"] == "0"
    assert "kubernetes-deployments" in spec["excluded"]
    assert result.run.cost_usd == Decimal("0")
    assert "execute" not in result.state  # plan-only stops after SPEC
    json.dumps(result.to_dict())

    messages = [e.message for e in result.run.logs]
    assert any(m.startswith("season 1: ") for m in messages)
    assert f"spec documents: {', '.join(SPEC_KEYS)}" in messages
    text = storage.read_bytes(SPEC_KEYS[0]).decode("utf-8")
    assert "WHEN a learner completes lesson s01e01" in text


def test_architect_cost_hours_and_notes(config, docker_map, storage):
    fake = FakeArchitect(cost="0.05")
    handler = CurriculumSpecHandler(lambda ctx: fake, storage_factory=lambda: storage, hours=10)
    result = agent_for(config, docker_map, handler).generate_course("Docker", mode="plan-only", level="intermediate")
    assert result.run.status == "completed", result.run.error
    assert result.run.cost_usd == Decimal("0.0500")

    (constraints,) = fake.constraints
    assert constraints.target_total_hours == 10 and constraints.level == "intermediate"
    spec = result.state["spec"]
    assert spec["changes"] == ["season 1 retitled"]
    assert spec["warnings"] == ["s02e01: no sandbox available"]
    assert spec["cost_usd"] == "0.0500"
    design = storage.read_bytes("courses/docker/spec/design.md").decode("utf-8")
    assert "## Curriculum Architect review" in design and "season 1 retitled" in design


def test_cost_cap_exceeded_fails(config, docker_map, storage):
    handler = CurriculumSpecHandler(lambda ctx: FakeArchitect(cost="5"), storage_factory=lambda: storage)
    result = agent_for(config, docker_map, handler).generate_course("Docker", mode="auto")  # cap $1.00
    assert result.run.status == "failed" and result.run.phase == "spec"
    assert isinstance(result.exception, CostCapExceededError)
    assert "exceeds the cost cap" in result.run.error


def test_architect_error_fails_with_clear_message(config, docker_map, storage):
    fake = FakeArchitect(error=ArchitectError("only 3 in-scope concepts"))
    handler = CurriculumSpecHandler(lambda ctx: fake, storage_factory=lambda: storage)
    result = agent_for(config, docker_map, handler).generate_course("Docker", mode="plan-only")
    assert result.run.status == "failed"
    assert isinstance(result.exception, SpecPhaseError)
    assert result.run.error == "SpecPhaseError: curriculum design failed: only 3 in-scope concepts"
    assert storage.list() == []


def test_placeholder_understand_falls_back(config, storage):
    handler = CurriculumSpecHandler(storage_factory=lambda: storage)
    result = OrchestratorAgent(config, handlers={"spec": handler}).generate_course("Docker", mode="plan-only")
    assert result.run.status == "completed"
    assert result.state["spec"]["placeholder"] is True
    assert result.state["spec"]["outline"] == {"seasons": []}
    assert storage.list() == []


def test_review_mode_rejection_pauses_with_documents(config, docker_map, storage):
    handler = CurriculumSpecHandler(storage_factory=lambda: storage)
    agent = agent_for(config, docker_map, handler, approval=lambda run, state: False)
    result = agent.generate_course("Docker", mode="review")
    assert result.run.status == "paused" and result.run.phase == "spec"
    assert result.state["spec"]["documents"] == SPEC_KEYS
    assert all(storage.exists(k) for k in SPEC_KEYS)


def test_cli_rejects_bad_hours(config):
    assert main(["--program", "Docker", "--hours", "0"], config=config) == 2
