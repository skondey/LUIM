"""Unit tests for gap research (task 7.2 follow-up). Fake LLM + fake web tool, no network."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.agents.gap_research import (
    SAFETY_NOTE_PREFIX,
    GapResearcher,
    is_safety_gap,
    make_research_more,
)
from ddi_ai.agents.research_models import (
    Concept,
    ConceptDraft,
    SourceRef,
    TopicMap,
    TopicMapDraft,
    merge_topic_maps,
    next_source_number,
)
from ddi_ai.agents.researcher import Researcher
from ddi_ai.config.loader import load_config
from ddi_ai.llm import LLMClient
from ddi_ai.research.types import Citation, PageContent
from ddi_ai.storage.files import LocalFileStorage

KEYS_ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef", "OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}
CREATED = datetime(2025, 1, 15, 10, 5, tzinfo=UTC)
HIVE_URL = "https://bees.example.org/hive"
SMOKER_URL = "https://bees.example.org/smoker"
STING_GAP = "Sting safety and allergy awareness"
SMOKER_GAP = "Handling bees and using a smoker"


# ------------------------------------------------------------------ fakes


class FakeLLM:
    def __init__(self, *replies: str):
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "choices": [{"message": {"role": "assistant", "content": self.replies.pop(0)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }


class KeywordWeb:
    """Pages for queries containing a keyword (lowercase)."""

    def __init__(self, pages: dict[str, list[PageContent]]):
        self.pages = pages
        self.queries: list[str] = []

    async def search(self, query, max_results=10):
        return []

    async def fetch(self, url):
        raise AssertionError("not used")

    async def search_and_fetch(self, query, max_results=5):
        self.queries.append(query)
        return [p for key, pages in self.pages.items() if key in query.lower() for p in pages][:max_results]


async def _no_sleep(_delay: float) -> None:
    return None


def page(url: str, title: str, text: str) -> PageContent:
    return PageContent(url=url, final_url=url, title=title, text=text, fetched_at=CREATED)


def source(i: int, url: str) -> SourceRef:
    return SourceRef(id=f"S{i}", citation=Citation(title=f"Doc {i}", url=url, accessed_at=CREATED))


def bee_map() -> TopicMap:
    return TopicMap(
        program_name="Beekeeping",
        resolved_name="Beekeeping",
        domain="science",
        categories=["Hive basics", "Colony care"],
        concepts=[
            Concept(id="hive-anatomy", name="Hive anatomy", category="Hive basics", difficulty="beginner",
                    source_ids=["S1"]),
            Concept(id="colony-roles", name="Colony roles", category="Colony care", difficulty="beginner",
                    prerequisites=["hive-anatomy"], source_ids=["S2"]),
        ],
        sources=[source(1, HIVE_URL), source(2, "https://bees.example.org/colony")],
        scope_notes=["Honey marketing is out of scope."],
        created_at=CREATED,
        review_required=True,
        review_reason="Safety-critical: stings can cause severe allergic reactions",
        practice_style="supervised_practice",
        practice_modalities=["simulation", "scenario_chat"],
        physical_skill=True,
        safety_notes=["Wear protective equipment"],
    )


def gap_reply(*concepts: dict, categories=(), scope_notes=()) -> str:
    return json.dumps({"categories": list(categories), "concepts": list(concepts), "scope_notes": list(scope_notes)})


def make(*replies: str, pages=None, storage=None) -> tuple[GapResearcher, FakeLLM, KeywordWeb]:
    fake = FakeLLM(*replies)
    llm = LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep)
    web = KeywordWeb(pages or {})
    return GapResearcher(Researcher(llm, web, storage)), fake, web


SMOKER_PAGES = {
    "smoker": [
        page(HIVE_URL, "Hive guide", "Already a source of the map."),  # dedupe against existing sources
        page(SMOKER_URL, "Using a smoker", "A smoker calms bees by masking alarm pheromones."),
    ]
}


# ------------------------------------------------------------------ tests


async def test_gap_research_adds_grounded_concepts(tmp_path) -> None:
    base = bee_map()
    reply = gap_reply(
        {"id": "smoker-use", "name": "Using a smoker", "summary": "Calming bees with smoke.",
         "category": "Hive basics", "prerequisites": ["hive-anatomy", "ghost-concept"],
         "source_ids": ["S3"], "gap": SMOKER_GAP},
        {"id": "smoker-fuel", "name": "Smoker fuel", "summary": "What to burn in a smoker.",
         "category": "Equipment", "prerequisites": ["smoker-use"], "source_ids": ["3"], "gap": SMOKER_GAP},
        {"id": "made-up", "name": "Invented concept", "category": "Hive basics", "source_ids": ["S1"]},
    )
    storage = LocalFileStorage(tmp_path)
    gaps, fake, web = make(reply, pages=SMOKER_PAGES, storage=storage)

    result = await gaps.research_gaps(base, [SMOKER_GAP, STING_GAP])
    tm = result.topic_map

    # Safety gap researched first, with a safety query; it found nothing and is reported.
    assert result.researched == [STING_GAP, SMOKER_GAP]
    assert web.queries[0] == f"Beekeeping {STING_GAP}"
    assert f"{STING_GAP} safety guidance" in web.queries
    assert result.failed == [STING_GAP]
    assert f"{SAFETY_NOTE_PREFIX}{STING_GAP}" in tm.scope_notes
    assert any(STING_GAP in w for w in result.warnings)

    # New concepts grounded in the new source only; numbering continues after S2.
    assert result.added_concepts == ["smoker-use", "smoker-fuel"]
    assert [s.id for s in tm.sources] == ["S1", "S2", "S3"]
    assert tm.sources[2].citation.url == SMOKER_URL and result.sources_added == 1
    assert tm.concept("smoker-use").prerequisites == ["hive-anatomy"]  # unknown prereq dropped
    assert tm.concept("smoker-fuel").source_ids == ["S3"]
    assert "made-up" not in {c.id for c in tm.concepts}
    assert tm.categories == ["Hive basics", "Colony care", "Equipment"]

    # Base metadata preserved.
    for name in ("program_name", "domain", "created_at", "review_required", "review_reason", "practice_style",
                 "practice_modalities", "physical_skill", "safety_notes"):
        assert getattr(tm, name) == getattr(base, name), name
    assert tm.concepts[:2] == base.concepts and tm.scope_notes[0] == base.scope_notes[0]

    # One researcher call whose source pack holds only the new source.
    assert len(fake.calls) == 1
    prompt = fake.calls[0]["messages"][-1]["content"]
    assert "S3 | Using a smoker" in prompt and HIVE_URL not in prompt and "hive-anatomy" in prompt
    assert result.cost_usd > 0

    # Artifacts in a new stamp directory.
    sources_key, map_key, notes_key = result.artifacts
    assert map_key.startswith("research/beekeeping/") and map_key.endswith("/topic_map.json")
    assert TopicMap.from_json(storage.read_bytes(map_key)) == tm
    assert [s["id"] for s in json.loads(storage.read_bytes(sources_key))] == ["S1", "S2", "S3"]
    notes = json.loads(storage.read_bytes(notes_key))
    assert notes["kind"] == "gap research" and notes["failed"] == [STING_GAP]


async def test_no_pages_means_no_llm_call_and_adapter_returns_none() -> None:
    base = bee_map()
    gaps, fake, _ = make()
    results: list = []
    research_more = make_research_more(gaps, base, results=results)
    assert await research_more(["Queen rearing"]) is None
    assert fake.calls == []
    assert results[0].failed == ["Queen rearing"] and results[0].added_concepts == []
    assert results[0].topic_map == base  # not a safety gap: nothing changes


def test_safety_gaps_first_and_never_dropped() -> None:
    todo, skipped = GapResearcher.order_gaps(["A", "B", "C", "First aid for stings", "Toxic plants"], max_gaps=2)
    assert [g.name for g in todo] == ["First aid for stings", "Toxic plants"]
    assert [g.name for g in skipped] == ["A", "B", "C"]
    assert is_safety_gap("Sting safety and allergy awareness")
    assert is_safety_gap("Handling bees", "risk of injury")
    assert not is_safety_gap("Testing tools") and not is_safety_gap("Existing listings")


def test_merge_skips_duplicates_breaks_cycles_and_rejects_clashing_sources() -> None:
    base = bee_map()
    extra = TopicMapDraft(
        resolved_name="",
        concepts=[
            ConceptDraft(id="hive-anatomy", name="Hive anatomy again", source_ids=["S3"]),
            ConceptDraft(id="a", name="Alpha", category="Hive basics", prerequisites=["b"], source_ids=["S3"]),
            ConceptDraft(id="b", name="Beta", category="hive basics", prerequisites=["a", "colony-roles"],
                         source_ids=["S3"]),
        ],
    )
    merged, fixes = merge_topic_maps(base, extra, [source(3, SMOKER_URL)])
    assert [c.id for c in merged.concepts] == ["hive-anatomy", "colony-roles", "a", "b"]
    assert any("already in the topic map" in f for f in fixes)
    assert any("cycle" in f for f in fixes)
    assert merged.categories == base.categories  # "hive basics" matched case-insensitively
    assert "colony-roles" in merged.concept("b").prerequisites
    assert next_source_number(merged) == 4
    with pytest.raises(ValueError, match="clash"):
        merge_topic_maps(base, extra, [source(2, SMOKER_URL)])


_IDS = st.sampled_from(["n1", "n2", "n3", "n4", "hive-anatomy", "colony-roles", "unknown"])


@settings(max_examples=50, deadline=None)
@given(st.lists(st.tuples(st.sampled_from(["n1", "n2", "n3", "n4"]), st.lists(_IDS, max_size=4)), max_size=6))
def test_merge_property_valid_and_base_preserved(drafts) -> None:
    """Any draft merges into a valid map: base concepts unchanged, new sources continue the numbering.

    **Validates: gap research merge (task 7.2 follow-up)**
    """
    base = bee_map()
    extra = TopicMapDraft(
        resolved_name="",
        concepts=[ConceptDraft(id=cid, name=cid.upper(), prerequisites=pre, source_ids=["S3"]) for cid, pre in drafts],
    )
    merged, _ = merge_topic_maps(base, extra, [source(3, SMOKER_URL)])
    assert merged.concepts[:2] == base.concepts
    assert [s.id for s in merged.sources] == ["S1", "S2", "S3"]
    assert len({c.id for c in merged.concepts}) == len(merged.concepts)
    assert TopicMap.from_json(merged.to_json()) == merged
