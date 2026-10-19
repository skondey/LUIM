"""UNDERSTAND phase backed by the Researcher (task 6.3, Req 2.1).

Fake researcher only: no network, LLM, Redis or database.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from ddi_ai.agents.research_models import Concept, SourceRef, TopicMap
from ddi_ai.agents.researcher import ResearchError, ResearchResult
from ddi_ai.config.loader import load_config
from ddi_ai.orchestrator.agent import (
    DEFAULT_HANDLERS,
    OrchestratorAgent,
    PhaseContext,
    SimulatedCrash,
    crash_handler,
    main,
)
from ddi_ai.orchestrator.phases import (
    CostCapExceededError,
    CurriculumSpecHandler,
    ResearchUnderstandHandler,
    build_default_handlers,
)
from ddi_ai.orchestrator.state_manager import InMemoryStateManager
from ddi_ai.research.types import Citation

NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture(scope="module")
def config():
    return load_config("test", env={})


def make_topic_map(program: str = "Docker") -> TopicMap:
    sources = [
        SourceRef(id="S1", citation=Citation(title="Docker overview", url="https://docs.docker.com/get-started/", accessed_at=NOW)),
        SourceRef(id="S2", citation=Citation(title="Docker Compose " + "x" * 200, url="https://docs.docker.com/compose/", accessed_at=NOW)),
    ]
    concepts = [
        Concept(id="images", name="Images", category="Basics", difficulty="beginner", source_ids=["S1"]),
        Concept(id="containers", name="Containers", category="Basics", difficulty="beginner",
                prerequisites=["images"], source_ids=["S1"]),
        Concept(id="compose", name="Compose", category="Tooling", difficulty="intermediate",
                prerequisites=["containers"], source_ids=["S2"]),
        Concept(id="k8s-operators", name="Kubernetes Operators", category="Tooling", difficulty="advanced",
                out_of_scope=True, suggested_home="Kubernetes"),
    ]
    return TopicMap(
        program_name=program, resolved_name="Docker", domain="software",
        categories=["Basics", "Tooling"], concepts=concepts, sources=sources, created_at=NOW,
    )


class FakeResearcher:
    def __init__(self, *, cost: str = "0.0123", error: Exception | None = None) -> None:
        self.calls: list[tuple[str, str | None, str]] = []
        self.cost = Decimal(cost)
        self.error = error

    async def research(self, program_name, *, level=None, language="en"):
        self.calls.append((program_name, level, language))
        if self.error is not None:
            raise self.error
        return ResearchResult(
            topic_map=make_topic_map(program_name),
            fixes=["concept id 'Images' normalized to 'images'"],
            artifacts=["research/docker/x/topic_map.json"],
            cost_usd=self.cost,
            tokens=1500,
        )


def handler_for(fake: FakeResearcher) -> ResearchUnderstandHandler:
    return ResearchUnderstandHandler(lambda ctx: fake)


def test_topic_map_stored_and_json_serializable(config):
    fake = FakeResearcher()
    result = OrchestratorAgent(config, handlers={"understand": handler_for(fake)}).generate_course(
        "Docker", mode="plan-only", level="intermediate", language="de"
    )
    assert result.run.status == "completed", result.run.error
    assert fake.calls == [("Docker", "intermediate", "de")]

    u = result.state["understand"]
    assert u["placeholder"] is False
    assert u["program_name"] == "Docker" and u["resolved_name"] == "Docker"
    assert u["domain"] == "software"
    assert TopicMap.from_dict(u["topic_map"]) == make_topic_map()
    assert u["sources"][0] == {"id": "S1", "title": "Docker overview", "url": "https://docs.docker.com/get-started/"}
    assert u["out_of_scope"] == ["k8s-operators"]
    assert u["cost_usd"] == "0.0123" and u["tokens"] == 1500
    assert u["fixes"] and u["artifacts"]
    json.dumps(result.to_dict())

    # spec placeholder notes the concept count but invents nothing
    assert result.state["spec"]["outline"] == {"seasons": [], "concept_count": 4}


def test_sources_findings_and_cost_logged(config):
    run = OrchestratorAgent(config, handlers={"understand": handler_for(FakeResearcher())}).generate_course(
        "Docker", mode="plan-only"
    ).run
    messages = [e.message for e in run.logs]
    assert "research found 2 sources" in messages
    assert any(m.startswith("source S1: Docker overview <https://docs.docker.com/get-started/>") for m in messages)
    s2 = next(e for e in run.logs if e.data.get("source_id") == "S2")
    assert len(s2.data["title"]) <= 80  # long titles truncated
    assert "topic map: 4 concepts in 2 categories" in messages
    assert any("Kubernetes Operators -> Kubernetes" in m for m in messages)
    assert "topic map repairs applied: 1" in messages
    assert any(m.startswith("research cost $0.0123") for m in messages)
    assert run.cost_usd == Decimal("0.0123")


def test_cost_is_quantized_and_cap_enforced(config):
    fake = FakeResearcher(cost="5.123456")  # test profile cap is $1.00
    result = OrchestratorAgent(config, handlers={"understand": handler_for(fake)}).generate_course(
        "Docker", mode="auto"
    )
    run = result.run
    assert run.status == "failed" and run.phase == "understand"
    assert isinstance(result.exception, CostCapExceededError)
    assert "exceeds the cost cap" in run.error
    assert run.cost_usd == Decimal("5.1235")
    assert "spec" not in result.state


def test_research_error_fails_run(config):
    fake = FakeResearcher(error=ResearchError("no sources could be fetched for 'Docker'"))
    result = OrchestratorAgent(config, handlers={"understand": handler_for(fake)}).generate_course(
        "Docker", mode="auto"
    )
    assert result.run.status == "failed"
    assert result.run.error == "ResearchError: no sources could be fetched for 'Docker'"
    assert "understand" not in result.state


def test_crash_in_spec_then_resume_does_not_rerun_research(config):
    store = InMemoryStateManager()
    fake = FakeResearcher()
    run_id = uuid4()
    with pytest.raises(SimulatedCrash):
        OrchestratorAgent(
            config, handlers={"understand": handler_for(fake), "spec": crash_handler()}, state_manager=store
        ).generate_course("Docker", mode="auto", run_id=run_id)
    assert len(fake.calls) == 1

    # new "process": a fresh handler wired to the same fake
    agent = OrchestratorAgent(config, handlers={"understand": handler_for(fake)}, state_manager=store)
    result = agent.resume(run_id)
    assert result.run.status == "completed"
    assert len(fake.calls) == 1
    assert result.state["understand"]["placeholder"] is False
    assert result.run.cost_usd == Decimal("0.0123")

    again = agent.resume(run_id, resume_from="understand")
    assert again.run.status == "completed"
    assert len(fake.calls) == 2
    assert again.run.cost_usd == Decimal("0.0246")


def test_handler_refuses_running_event_loop(config):
    handler = handler_for(FakeResearcher())

    async def inside() -> None:
        handler(None)  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="event loop"):
        asyncio.run(inside())


def test_build_default_handlers(config):
    assert build_default_handlers(config, live=False) == DEFAULT_HANDLERS
    live = build_default_handlers(config, live=True)
    assert isinstance(live["understand"], ResearchUnderstandHandler)
    assert isinstance(live["spec"], CurriculumSpecHandler)  # task 7.3: real SPEC after live research
    from ddi_ai.orchestrator.phases import ExecuteHandler, ScriptHandler, VoiceHandler
    from ddi_ai.orchestrator.stages import LessonStageRunner

    # task 9.3: lesson scripts, task 13.3: narration, then the optional per-course stages
    assert isinstance(live["execute"], ExecuteHandler)
    assert [type(h) for h in live["execute"].handlers] == [ScriptHandler, VoiceHandler, LessonStageRunner]


def test_cli_research_placeholder_and_default(config, capsys):
    assert main(["--program", "Docker", "--mode", "plan-only", "--research", "placeholder", "--json"],
                config=config) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["state"]["understand"]["placeholder"] is True

    # injected config defaults to placeholder research (no network)
    assert main(["--program", "Docker", "--mode", "plan-only", "--json"], config=config) == 0
    out, err = capsys.readouterr()
    assert json.loads(out)["state"]["understand"]["placeholder"] is True
    assert "research: placeholder" in err


def test_cli_rejects_bad_max_pages(config):
    assert main(["--program", "Docker", "--max-pages", "0"], config=config) == 2


def test_placeholder_understand_unchanged(config):
    def spy(ctx: PhaseContext) -> None:
        DEFAULT_HANDLERS["understand"](ctx)

    result = OrchestratorAgent(config, handlers={"understand": spy}).generate_course("Docker", mode="plan-only")
    assert result.state["spec"]["outline"] == {"seasons": []}
