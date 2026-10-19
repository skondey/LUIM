"""Unit tests for the Researcher sub-agent (task 6.2). No network: fake web tool + fake LLM."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

import ddi_ai.agents.researcher as researcher_module
from ddi_ai.agents.research_models import (
    ConceptDraft,
    SourceRef,
    TopicMap,
    TopicMapDraft,
    build_topic_map,
    slugify,
)
from ddi_ai.agents.researcher import Researcher, ResearchError
from ddi_ai.agents.subject_profiler import SubjectProfiler
from ddi_ai.config.loader import load_config
from ddi_ai.llm import LLMClient
from ddi_ai.prompts import load_prompt
from ddi_ai.research.types import Citation, PageContent
from ddi_ai.storage.files import LocalFileStorage

KEYS_ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef", "OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}
NOW = datetime(2025, 1, 15, 12, 0, tzinfo=UTC)


# ------------------------------------------------------------------ fakes


class FakeLLM:
    """Async stand-in for litellm.acompletion returning queued JSON strings."""

    def __init__(self, *replies: str):
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        content = self.replies.pop(0)
        finish_reason = "stop"
        if isinstance(content, tuple):  # (content, finish_reason)
            content, finish_reason = content
        return {
            "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": finish_reason}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }


class FakeWeb:
    """Returns the same pages for every query (so dedupe by final_url is exercised)."""

    def __init__(self, pages: list[PageContent]):
        self.pages = pages
        self.queries: list[str] = []

    async def search(self, query, max_results=10):
        return []

    async def fetch(self, url):
        raise AssertionError("not used")

    async def search_and_fetch(self, query, max_results=5):
        self.queries.append(query)
        return list(self.pages[:max_results])


async def _no_sleep(_delay: float) -> None:
    return None


def make_client(fake: FakeLLM) -> LLMClient:
    return LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep)


def make_page(i: int, title: str) -> PageContent:
    url = f"https://docs.example.org/python/page-{i}"
    return PageContent(
        url=url,
        final_url=url,
        title=title,
        text=f"{title}. Python covers variables, functions, classes, inheritance and asyncio coroutines.",
        fetched_at=NOW,
    )


def make_sources(n: int = 2) -> list[SourceRef]:
    return [
        SourceRef(id=f"S{i}", citation=Citation(title=f"Doc {i}", url=f"https://docs.example.org/{i}", accessed_at=NOW))
        for i in range(1, n + 1)
    ]


PYTHON_PAGES = [make_page(1, "Python Tutorial"), make_page(2, "Python Classes"), make_page(3, "asyncio docs")]


def concept(cid, category="Fundamentals", prereqs=(), sources=("S1",), **extra) -> dict:
    return {
        "id": cid,
        "name": cid.replace("-", " ").title(),
        "summary": f"About {cid}.",
        "category": category,
        "difficulty": extra.pop("difficulty", "beginner"),
        "prerequisites": list(prereqs),
        "source_ids": list(sources),
        **extra,
    }


PYTHON_DRAFT = {
    "resolved_name": "Python",
    "domain": "software",
    "summary": "A general-purpose programming language.",
    "categories": ["Fundamentals", "Object-Oriented Programming", "Async & Concurrency"],
    "concepts": [
        # 'classes' is listed before its prerequisite 'functions' on purpose.
        concept("classes", "Object-Oriented Programming", ["functions"], ["S2"], difficulty="intermediate"),
        concept("variables"),
        concept("functions", prereqs=["variables"]),
        concept("inheritance", "Object-Oriented Programming", ["classes"], ["S2"], difficulty="intermediate"),
        concept("asyncio", "Async & Concurrency", ["functions"], ["S3"], difficulty="advanced"),
        concept("coroutines", "Async & Concurrency", ["asyncio"], ["S3"], difficulty="advanced"),
    ],
    "scope_notes": [],
}


def run_python(storage=None, draft=PYTHON_DRAFT):
    fake = FakeLLM(json.dumps(draft))
    web = FakeWeb(PYTHON_PAGES)
    researcher = Researcher(make_client(fake), web, storage)
    result = asyncio.run(researcher.research("Python"))
    return result, fake, web


# ------------------------------------------------------------------ tests


def test_python_topic_map_has_core_categories_and_ordering():
    result, fake, web = run_python()
    tm = result.topic_map
    cats = " ".join(tm.categories).lower()
    assert "fundamental" in cats and "object" in cats and "async" in cats
    assert tm.resolved_name == "Python" and tm.domain == "software"
    assert web.queries == [
        "Python official documentation",
        "Python getting started guide",
        "Python core concepts",
        "Python tutorial",
    ]
    assert len(fake.calls) == 1
    assert result.tokens == 150

    order = [c.id for c in tm.ordered_concepts()]
    assert sorted(order) == sorted(c.id for c in tm.concepts)
    for c in tm.concepts:
        for p in c.prerequisites:
            assert order.index(p) < order.index(c.id)
    assert order[0] == "variables"


def test_citations_come_from_fetched_pages_not_llm():
    result, fake, _ = run_python()
    tm = result.topic_map
    # Pages repeat across queries; dedupe by final_url keeps 3 sources.
    assert [s.id for s in tm.sources] == ["S1", "S2", "S3"]
    assert [s.citation for s in tm.sources] == [p.citation for p in PYTHON_PAGES]
    assert "http" not in json.dumps(PYTHON_DRAFT)
    # The source pack sent to the model contains the numbered sources.
    user_msg = fake.calls[0]["messages"][-1]["content"]
    assert "S1 | Python Tutorial | https://docs.example.org/python/page-1" in user_msg


def test_unknown_prerequisite_and_source_dropped_and_recorded():
    draft = TopicMapDraft.model_validate(
        {
            "resolved_name": "Python",
            "domain": "software",
            "categories": ["Fundamentals"],
            "concepts": [concept("variables", prereqs=["ghost"], sources=["S1", "S9"])],
        }
    )
    tm, fixes = build_topic_map("Python", draft, make_sources())
    assert tm.concepts[0].prerequisites == []
    assert tm.concepts[0].source_ids == ["S1"]
    assert any("ghost" in f for f in fixes)
    assert any("S9" in f for f in fixes)


def test_cycle_is_broken_deterministically_and_recorded():
    draft = TopicMapDraft(
        resolved_name="X",
        categories=["Fundamentals"],
        concepts=[ConceptDraft.model_validate(concept("a", prereqs=["b"])), ConceptDraft.model_validate(concept("b", prereqs=["a"]))],
    )
    tm, fixes = build_topic_map("X", draft, make_sources())
    assert tm.concept("a").prerequisites == ["b"]
    assert tm.concept("b").prerequisites == []
    assert any("cycle" in f and "'b' -> 'a'" in f for f in fixes)
    assert [c.id for c in tm.ordered_concepts()] == ["b", "a"]


def test_ids_slugified_categories_added():
    draft = TopicMapDraft(
        resolved_name="Python",
        categories=[],
        concepts=[
            ConceptDraft(id="List Comprehensions", name="List Comprehensions", category="Data Structures", difficulty="beginner"),
            ConceptDraft(id="Generators", name="Generators", category="data structures", difficulty="intermediate",
                         prerequisites=["List Comprehensions"]),
        ],
    )
    tm, fixes = build_topic_map("Python", draft, [])
    assert [c.id for c in tm.concepts] == ["list-comprehensions", "generators"]
    assert tm.concept("generators").prerequisites == ["list-comprehensions"]
    assert tm.categories == ["Data Structures"]
    assert any("normalized" in f for f in fixes) and any("added to categories" in f for f in fixes)


def test_out_of_scope_preserved():
    draft = TopicMapDraft.model_validate(
        {
            "resolved_name": "Docker",
            "domain": "cloud",
            "categories": ["Containers"],
            "concepts": [
                concept("containers", "Containers"),
                concept("kubernetes-pods", "Containers", ["containers"], out_of_scope=True,
                        suggested_home="Kubernetes", confidence=0.4),
            ],
        }
    )
    tm, _ = build_topic_map("Docker", draft, make_sources())
    pod = tm.concept("kubernetes-pods")
    assert pod.out_of_scope and pod.suggested_home == "Kubernetes" and pod.confidence == 0.4


def test_zero_pages_raises_without_llm_call():
    fake = FakeLLM()
    researcher = Researcher(make_client(fake), FakeWeb([]))
    with pytest.raises(ResearchError, match="no sources could be fetched"):
        asyncio.run(researcher.research("Python"))
    assert fake.calls == []


def test_artifacts_written_and_round_trip(tmp_path):
    storage = LocalFileStorage(tmp_path)
    result, _, _ = run_python(storage)
    assert len(result.artifacts) == 2
    sources_key, map_key = result.artifacts
    assert sources_key.startswith("research/python/") and sources_key.endswith("/sources.json")
    assert map_key.endswith("/topic_map.json")
    assert TopicMap.from_json(storage.read_bytes(map_key)) == result.topic_map
    sources = json.loads(storage.read_bytes(sources_key))
    assert [s["id"] for s in sources] == ["S1", "S2", "S3"]


def test_each_research_call_uses_a_fresh_conversation():
    docker_draft = dict(PYTHON_DRAFT, resolved_name="Docker")
    fake = FakeLLM(json.dumps(PYTHON_DRAFT), json.dumps(docker_draft))
    researcher = Researcher(make_client(fake), FakeWeb(PYTHON_PAGES))
    asyncio.run(researcher.research("Python"))
    asyncio.run(researcher.research("Docker"))
    first, second = fake.calls[0]["messages"], fake.calls[1]["messages"]
    assert len(first) == len(second) == 2
    assert first is not second
    assert "Program: Python" in first[-1]["content"]
    assert "Program: Python" not in second[-1]["content"]
    assert "Program: Docker" in second[-1]["content"]


def test_load_prompt_rejects_path_traversal():
    assert "JSON" in load_prompt("researcher", "system")
    for bad in ("..", "../researcher", "a/b"):
        with pytest.raises(ValueError):
            load_prompt(bad, "system")
    with pytest.raises(ValueError):
        load_prompt("researcher", "..")
    with pytest.raises(ValueError):
        load_prompt("researcher", "system", version="..")


def test_researcher_role_uses_larger_output_budget_and_size_limits():
    client = make_client(FakeLLM())
    assert client.resolve_route("researcher").max_tokens == 16000
    result, fake, _ = run_python()
    call = fake.calls[0]
    assert call["max_tokens"] == 16000
    prompt = call["messages"][-1]["content"]
    assert "At most 40 concepts" in prompt
    assert "at most 25 words" in prompt and "minified JSON" in prompt
    assert "{{" not in prompt


def test_truncated_topic_map_becomes_truncation_research_error():
    cut = json.dumps(PYTHON_DRAFT)[:200]
    fake = FakeLLM((cut, "length"), (cut, "length"))
    researcher = Researcher(make_client(fake), FakeWeb(PYTHON_PAGES))
    with pytest.raises(ResearchError) as info:
        asyncio.run(researcher.research("Python"))
    assert info.value.truncated is True
    assert "truncated at max_tokens=32000" in str(info.value)
    assert [c["max_tokens"] for c in fake.calls] == [16000, 32000]


def test_cli_reports_truncation_and_cost_on_failure(monkeypatch, capsys):
    async def failing_run(args, state=None):
        if state is not None:
            state["llm"] = SimpleNamespace(usage=SimpleNamespace(cost_usd=Decimal("0.19")))
        raise ResearchError("reply truncated at max_tokens=16000", truncated=True)

    monkeypatch.setattr(researcher_module, "_run", failing_run)
    assert researcher_module.main(["--program", "Docker"]) == 1
    err = capsys.readouterr().err
    assert "too long and got cut off" in err and "--max-pages 4" in err
    assert "llm.router.researcher.max_tokens" in err
    assert "$0.1900" in err


def test_cli_failure_message_without_truncation():
    assert researcher_module._failure_message(ResearchError("boom")) == "Research failed: boom"


# ------------------------------------------------------- domain generalization

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def law_page(url: str, title: str) -> PageContent:
    return PageContent(
        url=url,
        final_url=url,
        title=title,
        text=f"{title}. Contract formation requires offer, acceptance and consideration; breach leads to remedies.",
        fetched_at=NOW,
    )


BLOG_PAGE = law_page("https://lawtips.example.com/contracts-101", "Contracts 101 blog")
EDU_PAGE = law_page("https://law.example.edu/contracts/syllabus", "Contracts syllabus")

LAW_DRAFT = {
    "resolved_name": "Contract Law",
    "domain": "law",
    "summary": "The law of legally enforceable agreements.",
    "categories": ["Formation", "Performance and Breach", "Remedies"],
    "concepts": [
        concept("offer-and-acceptance", "Formation", sources=["S1"]),
        concept("consideration", "Formation", ["offer-and-acceptance"], ["S1"]),
        concept("breach", "Performance and Breach", ["consideration"], ["S2"], difficulty="intermediate"),
        concept("damages", "Remedies", ["breach"], ["S1", "S2"], difficulty="intermediate"),
    ],
    "scope_notes": [],
}


def run_law(draft=LAW_DRAFT, **kwargs):
    fake = FakeLLM(json.dumps(draft))
    web = FakeWeb([BLOG_PAGE, EDU_PAGE])
    result = asyncio.run(Researcher(make_client(fake), web).research("Contract Law", **kwargs))
    return result, fake, web


def test_python_prompt_has_software_domain_hint():
    result, fake, _ = run_python()
    prompt = fake.calls[0]["messages"][-1]["content"]
    assert "correct it if the sources show otherwise): software" in prompt
    assert "Domain notes: none" in prompt
    assert result.classified_domain == "software" and not result.topic_map.review_required
    assert result.topic_map.practice_style == "sandbox"


def test_contract_law_uses_law_templates_hint_and_review_flag():
    result, fake, web = run_law()
    assert web.queries == [
        "Contract Law principles overview",
        "Contract Law key cases and doctrines",
        "Contract Law course syllabus",
        "Contract Law textbook chapter outline",
    ]
    assert result.queries == web.queries
    messages = fake.calls[0]["messages"]
    assert "any subject" in messages[0]["content"]  # domain-neutral v2 system prompt
    prompt = messages[-1]["content"]
    assert "correct it if the sources show otherwise): law" in prompt
    assert researcher_module.ADVICE_GUARD in prompt
    assert "{{" not in prompt

    tm = result.topic_map
    assert tm.domain == "law" and result.classified_domain == "law"
    assert tm.review_required and result.review_required
    assert "human review" in tm.review_reason and tm.review_reason == result.review_reason
    assert tm.practice_style == "case_analysis"


def test_preferred_sources_ranked_first_stably():
    result, fake, _ = run_law()
    # The fake search returns the blog first; the .edu page becomes S1.
    assert [s.citation.url for s in result.topic_map.sources] == [EDU_PAGE.final_url, BLOG_PAGE.final_url]
    assert "S1 | Contracts syllabus" in fake.calls[0]["messages"][-1]["content"]

    profile = researcher_module.profile_for("law")
    other_blog = law_page("https://another.example.com/post", "Another blog")
    ranked = Researcher.rank_pages([BLOG_PAGE, other_blog, EDU_PAGE], profile)
    assert ranked == [EDU_PAGE, BLOG_PAGE, other_blog]


def test_review_flag_not_downgraded_when_model_changes_domain():
    result, _, _ = run_law(draft=dict(LAW_DRAFT, domain="humanities"))
    tm = result.topic_map
    assert tm.domain == "humanities" and tm.practice_style == "essay_discussion"
    assert tm.review_required and "Legal" in tm.review_reason


def test_explicit_domain_overrides_classification():
    result, fake, web = run_law(draft=dict(LAW_DRAFT, domain="humanities"), domain="humanities")
    assert web.queries[0] == "Contract Law introduction"
    assert result.classified_domain == "humanities"
    assert not result.topic_map.review_required and result.topic_map.review_reason is None
    assert "Domain notes: none" in fake.calls[0]["messages"][-1]["content"]


def test_unknown_explicit_domain_rejected_without_calls():
    fake = FakeLLM()
    web = FakeWeb([EDU_PAGE])
    with pytest.raises(ResearchError, match="unknown domain"):
        asyncio.run(Researcher(make_client(fake), web).research("Contract Law", domain="astrology"))
    assert web.queries == [] and fake.calls == []


def test_unknown_model_domain_becomes_other():
    draft = TopicMapDraft.model_validate({"resolved_name": "X", "domain": " Astrology "})
    assert draft.domain == "other"
    assert TopicMapDraft.model_validate({"resolved_name": "X", "domain": "LAW"}).domain == "law"


def test_old_topic_map_json_without_domain_metadata_loads():
    raw = (FIXTURES / "topic_map_docker.json").read_text(encoding="utf-8")
    assert "review_required" not in raw
    assert "practice_modalities" not in raw and "physical_skill" not in raw
    tm = TopicMap.from_json(raw)
    assert tm.domain == "software"
    assert tm.review_required is False and tm.review_reason is None and tm.practice_style is None
    assert tm.practice_modalities == [] and tm.physical_skill is False and tm.safety_notes == []
    assert tm.subject_profile_source is None


# ------------------------------------------------------- any subject (profiler)


def bee_page(url: str, title: str) -> PageContent:
    return PageContent(
        url=url,
        final_url=url,
        title=title,
        text=f"{title}. Honey bee colonies need hive inspections, swarm control and varroa mite management.",
        fetched_at=NOW,
    )


BEE_BLOG = bee_page("https://beeblog.example.com/start", "My bee blog")
BEE_EXT = bee_page("https://extension.example.edu/bees", "Beekeeping basics (extension)")

BEE_PROFILE = {
    "subject": "Beekeeping",
    "domain": "science",
    "field_description": "Keeping honey bee colonies.",
    "search_queries": ["Beekeeping fundamentals", "hive inspection guide", "Beekeeping course syllabus",
                       "Beekeeping extension service guide", "Beekeeping safety"],
    "authoritative_source_types": ["agricultural extension services"],
    "preferred_source_hints": [".edu", "extension."],
    "review_required": False,
    "safety_notes": ["involves live animals and stings"],
    "practice_modalities": ["case_analysis", "quiz_only"],
    "physical_skill": True,
    "confidence": 0.8,
}

BEE_DRAFT = {
    "resolved_name": "Beekeeping",
    "domain": "science",
    "summary": "Managing honey bee colonies.",
    "categories": ["Colony Basics", "Hive Management"],
    "concepts": [
        concept("colony-structure", "Colony Basics", sources=["S1"]),
        concept("hive-inspection", "Hive Management", ["colony-structure"], ["S1", "S2"]),
        concept("varroa-management", "Hive Management", ["hive-inspection"], ["S1"], difficulty="intermediate"),
    ],
    "scope_notes": [],
}


def run_with_profiler(program, *replies, pages=(BEE_BLOG, BEE_EXT)):
    fake = FakeLLM(*replies)
    client = make_client(fake)
    web = FakeWeb(list(pages))
    researcher = Researcher(client, web, profiler=SubjectProfiler(client))
    result = asyncio.run(researcher.research(program))
    return result, fake, web


def test_beekeeping_with_profiler_uses_profile_queries_notes_and_metadata():
    result, fake, web = run_with_profiler("Beekeeping", json.dumps(BEE_PROFILE), json.dumps(BEE_DRAFT))
    assert len(fake.calls) == 2
    assert fake.calls[0]["max_tokens"] == 1500  # profiler role (cheap route)
    profile = result.profile
    assert profile is not None and profile.source == "llm"
    assert web.queries == profile.search_queries[:4] == result.queries
    assert web.queries[1] == "Beekeeping hive inspection guide"
    assert all("Beekeeping" in q for q in web.queries)

    prompt = fake.calls[1]["messages"][-1]["content"]
    assert "correct it if the sources show otherwise): science" in prompt
    assert researcher_module.PHYSICAL_SKILL_NOTE in prompt
    assert "involves live animals and stings" in prompt and researcher_module.ADVICE_GUARD in prompt
    assert "{{" not in prompt

    tm = result.topic_map
    assert [s.citation.url for s in tm.sources] == [BEE_EXT.final_url, BEE_BLOG.final_url]  # profile hints rank
    assert tm.practice_modalities == ["case_analysis", "quiz_only"]
    assert tm.physical_skill is True
    assert tm.safety_notes == ["involves live animals and stings"]
    assert tm.subject_profile_source == "llm"
    assert tm.practice_style == "lab_simulation"  # kept for compatibility (final table domain)
    assert not tm.review_required
    assert TopicMap.from_json(tm.to_json()) == tm


def test_table_subject_with_profiler_makes_no_extra_llm_call():
    result, fake, web = run_with_profiler("Contract Law", json.dumps(LAW_DRAFT), pages=(BLOG_PAGE, EDU_PAGE))
    assert len(fake.calls) == 1
    assert web.queries[0] == "Contract Law principles overview"
    tm = result.topic_map
    assert tm.subject_profile_source == "table" and tm.practice_modalities == ["case_analysis"]
    assert tm.review_required and "human review" in tm.review_reason


def test_profiler_failure_falls_back_and_research_continues():
    result, fake, web = run_with_profiler("Beekeeping", "nope", "nope again", json.dumps(BEE_DRAFT))
    assert len(fake.calls) == 3
    assert result.profile.source == "fallback"
    assert web.queries[0] == "Beekeeping introduction"
    assert result.topic_map.subject_profile_source == "fallback"
    # Fallback defers practice metadata to the final (model-chosen) domain.
    assert result.topic_map.practice_modalities == ["lab_simulation", "simulation"]


def test_cli_no_profiler_flag_parses(monkeypatch):
    seen = {}

    async def fake_run(args, state=None):
        seen["no_profiler"] = args.no_profiler
        raise ResearchError("stop")

    monkeypatch.setattr(researcher_module, "_run", fake_run)
    assert researcher_module.main(["--program", "Beekeeping", "--no-profiler"]) == 1
    assert seen["no_profiler"] is True


def test_slugify():
    assert slugify("Async & Concurrency") == "async-concurrency"
    assert slugify("  --Hello World--  ") == "hello-world"
    assert slugify("!!!") == "concept"


def test_gather_pages_for_queries_dedupes_excludes_and_caps():
    web = FakeWeb(PYTHON_PAGES)
    researcher = Researcher(make_client(FakeLLM()), web)
    pages = asyncio.run(
        researcher.gather_pages_for_queries(
            ["q1", "q2"], (), max_pages=2, exclude_urls=[PYTHON_PAGES[0].final_url + "/"]
        )
    )
    # Each query returns pages 1-2; page 1 is excluded (trailing slash ignored), page 2 kept once.
    assert [p.final_url for p in pages] == [PYTHON_PAGES[1].final_url]
    assert web.queries == ["q1", "q2"]
