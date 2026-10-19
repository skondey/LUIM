"""Unit tests for the SubjectProfiler (any-subject research planning). No network: fake LLM."""

from __future__ import annotations

import asyncio
import json
import logging
import string

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from ddi_ai.agents.domains import PROFILES, is_known
from ddi_ai.agents.research_models import DOMAINS
from ddi_ai.agents.subject_profiler import (
    SubjectProfile,
    SubjectProfileDraft,
    SubjectProfiler,
    clean_hint,
    hint_error,
    profile_from_draft,
    table_profile,
)
from ddi_ai.config.loader import load_config
from ddi_ai.llm import LLMClient
from ddi_ai.models.practice import DEMO_KINDS, PRACTICE_MODALITIES
from ddi_ai.storage.files import LocalFileStorage

KEYS_ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef", "OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}


class FakeLLM:
    """Async stand-in for litellm.acompletion returning queued JSON strings."""

    def __init__(self, *replies: str):
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "choices": [{"message": {"role": "assistant", "content": self.replies.pop(0)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 80, "completion_tokens": 40},
        }


async def _no_sleep(_delay: float) -> None:
    return None


def make_profiler(*replies: str, storage=None) -> tuple[SubjectProfiler, FakeLLM]:
    fake = FakeLLM(*replies)
    client = LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep)
    return SubjectProfiler(client, storage), fake


def run(profiler: SubjectProfiler, program: str, **kwargs) -> SubjectProfile:
    return asyncio.run(profiler.profile(program, **kwargs))


BEE_REPLY = {
    "subject": "Beekeeping",
    "domain": "science",
    "field_description": "The care and management of honey bee colonies for pollination and hive products.",
    "search_queries": [
        "Beekeeping fundamentals",
        "beekeeping hive management guide",
        "honey bee colony health basics",
        "Beekeeping course syllabus",
        "beekeeping fundamentals",
        "https://example.org beekeeping",
    ],
    "authoritative_source_types": ["national beekeeping associations", "agricultural extension services"],
    "named_bodies": [{"name": "FAO", "confidence": 0.8}, {"name": "Imaginary Bee Council", "confidence": 0.2}],
    "preferred_source_hints": [".EDU", "extension.", "https://www.fao.org/", "bad hint with spaces"],
    "review_required": False,
    "review_reason": None,
    "safety_notes": ["involves live animals and stings"],
    "practice_modalities": ["case_analysis", "Quiz Only", "video"],
    "physical_skill": True,
    "confidence": 0.8,
}


def valid_profile_kwargs(**overrides) -> dict:
    data = {
        "subject": "Wine Making",
        "domain": "other",
        "search_queries": [f"Wine Making {s}" for s in ("basics", "syllabus", "guide", "standards")],
        "practice_modalities": ["case_analysis"],
    }
    data.update(overrides)
    return data


# ------------------------------------------------------------ shared vocabularies


def test_practice_and_demo_vocabularies_are_stable():
    assert PRACTICE_MODALITIES == (
        "none", "terminal_sandbox", "code_sandbox", "spreadsheet_task", "document_task", "simulation",
        "scenario_chat", "case_analysis", "problem_set", "lab_simulation", "design_task", "quiz_only",
    )
    assert DEMO_KINDS == ("none", "slides", "animation", "worked_example", "screen_capture", "generated_video")


def test_is_known():
    assert is_known("software") and is_known("law")
    assert not is_known("other") and not is_known("astrology") and not is_known(None)


# ------------------------------------------------------------ table fast path


def test_docker_uses_table_without_llm_call():
    profiler, fake = make_profiler()
    p = run(profiler, "Docker")
    assert fake.calls == []
    assert p.source == "table" and p.domain == "software"
    assert p.practice_modalities == ["terminal_sandbox", "code_sandbox"]
    assert p.search_queries[0] == "Docker official documentation"
    assert not p.review_required and not p.physical_skill


def test_contract_law_table_profile_is_case_analysis_with_review():
    profiler, fake = make_profiler()
    p = run(profiler, "Contract Law")
    assert fake.calls == []
    assert p.domain == "law" and p.practice_modalities == ["case_analysis"]
    assert p.review_required and "human review" in p.review_reason


def test_welding_is_a_physical_skill():
    profiler, fake = make_profiler()
    p = run(profiler, "Welding")
    assert fake.calls == []
    assert p.domain == "trades" and p.physical_skill and p.review_required
    assert p.safety_notes


def test_every_table_domain_builds_a_valid_profile():
    for domain in PROFILES:
        p = table_profile("Some Subject", domain)
        assert p.domain == domain and 4 <= len(p.search_queries) <= 6
        assert len(p.preferred_source_hints) <= 10


# ------------------------------------------------------------------ LLM path


def test_beekeeping_uses_one_llm_call_and_is_repaired():
    profiler, fake = make_profiler(json.dumps(BEE_REPLY))
    p = run(profiler, "Beekeeping")
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["max_tokens"] == 1500 and "haiku" in call["model"]
    prompt = call["messages"][-1]["content"]
    assert "Program: Beekeeping" in prompt and "{{" not in prompt and "minified JSON" in prompt
    assert "terminal_sandbox" in prompt  # modality vocabulary offered to the model

    assert p.source == "llm" and p.domain == "science" and p.physical_skill
    assert p.search_queries == [
        "Beekeeping fundamentals",
        "beekeeping hive management guide",
        "Beekeeping honey bee colony health basics",  # subject prepended
        "Beekeeping course syllabus",
    ]  # duplicate and URL query dropped
    assert all("beekeeping" in q.lower() for q in p.search_queries)
    assert p.preferred_source_hints == [".edu", "extension.", "fao.org"]
    assert p.practice_modalities == ["case_analysis", "quiz_only"]
    assert [b.name for b in p.named_bodies] == ["FAO"]
    assert p.safety_notes == ["involves live animals and stings"]
    assert not p.review_required and p.review_reason is None


def test_review_without_reason_is_repaired_and_short_query_list_padded():
    reply = {
        "subject": "Aviation Ground School",
        "domain": "other",
        "search_queries": ["private pilot ground school syllabus", "Aviation Ground School exam topics"],
        "review_required": True,
        "review_reason": None,
        "safety_notes": ["aviation safety-critical"],
        "practice_modalities": ["simulation", "quiz_only"],
        "physical_skill": True,
    }
    profiler, fake = make_profiler(json.dumps(reply))
    p = run(profiler, "Aviation Ground School")
    assert len(fake.calls) == 1 and p.source == "llm"
    assert p.review_required and "human review" in p.review_reason
    assert p.search_queries[0] == "Aviation Ground School private pilot ground school syllabus"
    assert 4 <= len(p.search_queries) <= 6
    assert all("aviation ground school" in q.lower() for q in p.search_queries)


def test_review_flag_follows_table_for_sensitive_domain():
    draft = SubjectProfileDraft.model_validate(
        {"subject": "Herbal Remedies", "domain": "health", "search_queries": [], "review_required": False}
    )
    p, fixes = profile_from_draft("Herbal Remedies", draft)
    assert p.review_required and "Medical" in p.review_reason
    assert any("generic query" in f for f in fixes)


def test_llm_failure_falls_back_to_generic_profile(caplog):
    profiler, fake = make_profiler("not json", "still not json")
    with caplog.at_level(logging.WARNING, logger="ddi_ai.agents.subject_profiler"):
        p = run(profiler, "Beekeeping")
    assert len(fake.calls) == 2  # first try + one repair attempt
    assert p.source == "fallback" and p.domain == "other"
    assert p.search_queries == PROFILES["other"].queries("Beekeeping")
    assert "falling back" in caplog.text


def test_profiles_are_cached_in_process_and_on_disk(tmp_path):
    storage = LocalFileStorage(tmp_path)
    profiler, fake = make_profiler(json.dumps(BEE_REPLY), storage=storage)
    first = run(profiler, "Beekeeping")
    second = run(profiler, "  beekeeping ")
    assert len(fake.calls) == 1 and second is first
    assert len(storage.list("research-cache/profiles")) == 1

    fresh, fresh_fake = make_profiler(storage=storage)
    assert run(fresh, "Beekeeping") == first
    assert fresh_fake.calls == []


def test_force_llm_and_explicit_domain():
    profiler, fake = make_profiler(json.dumps(dict(BEE_REPLY, subject="Docker", search_queries=["Docker images"])))
    p = run(profiler, "Docker", force_llm=True)
    assert len(fake.calls) == 1 and p.source == "llm"
    explicit = run(profiler, "Beekeeping", domain="science")
    assert explicit.source == "table" and explicit.domain == "science" and len(fake.calls) == 1
    with pytest.raises(ValueError):
        run(profiler, "Beekeeping", domain="astrology")


# --------------------------------------------------------------- strict model


def test_invalid_hints_rejected_by_model_and_cleaned_from_drafts():
    for bad in ("HTTPS://imo.org", "has space.org", "https://imo.org", "x" * 41, ".."):
        assert hint_error(bad) is not None
        with pytest.raises(ValidationError):
            SubjectProfile(**valid_profile_kwargs(preferred_source_hints=[bad]))
    assert clean_hint("HTTPS://www.IMO.org/") == "imo.org"
    assert clean_hint("bad hint") is None
    assert SubjectProfile(**valid_profile_kwargs(preferred_source_hints=[".gov", "imo.org", "/docs"]))


def test_strict_model_rejects_inconsistent_profiles():
    with pytest.raises(ValidationError, match="review_reason"):
        SubjectProfile(**valid_profile_kwargs(review_required=True))
    with pytest.raises(ValidationError, match="does not mention the subject"):
        SubjectProfile(**valid_profile_kwargs(search_queries=["grapes", "Wine Making a", "Wine Making b", "Wine Making c"]))
    with pytest.raises(ValidationError):
        SubjectProfile(**valid_profile_kwargs(search_queries=["Wine Making basics"]))  # fewer than 4
    with pytest.raises(ValidationError):
        SubjectProfile(**valid_profile_kwargs(practice_modalities=["video"]))
    with pytest.raises(ValidationError):
        SubjectProfile(**valid_profile_kwargs(unexpected="x"))  # extra=forbid


# ------------------------------------------------------------ property test

SUBJECTS = ["Beekeeping", "Wine Making", "Maritime Navigation", "Real Estate", "Music Production"]
WORDS = st.text(alphabet=string.ascii_letters + " ", max_size=40)


@settings(max_examples=60, deadline=None)
@given(
    subject=st.sampled_from(SUBJECTS),
    queries=st.lists(WORDS, max_size=10),
    hints=st.lists(st.text(max_size=50), max_size=14),
    modalities=st.lists(st.sampled_from([*PRACTICE_MODALITIES, "video", "Quiz Only"]), max_size=8),
    domain=st.sampled_from([*DOMAINS, "astrology"]),
    review=st.booleans(),
)
def test_any_draft_repairs_into_a_valid_profile(subject, queries, hints, modalities, domain, review):
    """Any lenient draft becomes a strict profile: 4-6 unique queries naming the subject, valid hints."""
    draft = SubjectProfileDraft(
        subject=subject,
        domain=domain,
        search_queries=queries,
        preferred_source_hints=hints,
        practice_modalities=modalities,
        review_required=review,
    )
    p, _ = profile_from_draft(subject, draft)
    assert 4 <= len(p.search_queries) <= 6
    assert all(subject.lower() in q.lower() for q in p.search_queries)
    assert len({q.lower() for q in p.search_queries}) == len(p.search_queries)
    assert all(hint_error(h) is None for h in p.preferred_source_hints) and len(p.preferred_source_hints) <= 10
    assert 1 <= len(p.practice_modalities) <= 5
    assert p.review_required >= review and (not p.review_required or p.review_reason)
