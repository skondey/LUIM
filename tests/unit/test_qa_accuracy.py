"""Unit tests for the technical accuracy gate (task 24.2; Req 2.9). Fake LLM, no network."""

from __future__ import annotations

import json

from ddi_ai.agents.scriptwriter import LexicalResearchRetriever, ResearchSnippet
from ddi_ai.config.loader import load_config
from ddi_ai.llm import LLMClient
from ddi_ai.qa.accuracy import check_accuracy
from ddi_ai.storage.files import LocalFileStorage

KEYS_ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef", "OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}
SLUG = "docker-basics"
NARRATION = "Docker images are built from layers. The docker ps command lists running containers."


class FakeLLM:
    def __init__(self, reply: str):
        self.reply = reply
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "choices": [{"message": {"role": "assistant", "content": self.reply}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }


async def _no_sleep(_delay: float) -> None:
    return None


def script(*, commands=("docker ps",), section_citations=("S1",)) -> dict:
    return {
        "lesson_id": "l1", "lesson_title": "Running containers", "technical": True, "physical_skill": False,
        "sections": [
            {"id": "shot_01", "section": "concept", "shot": "slide", "narration": NARRATION,
             "citations": list(section_citations), "samples": []},
            {"id": "shot_02", "section": "demo", "shot": "screen_capture", "attrs": {"demo": "screen_capture"},
             "narration": "Let's list containers.", "citations": [],
             "samples": [{"kind": "terminal", "code": "\n".join(commands), "commands": list(commands)}]},
        ],
        "citations": [{"id": "S1", "title": "Docker docs", "url": "https://docs.docker.com/"}],
    }


def storage_with(tmp_path, doc: dict, shot_labels=("docker ps",), failed: bool = False) -> LocalFileStorage:
    storage = LocalFileStorage(tmp_path)
    storage.save(f"courses/{SLUG}/scripts/l1.json", json.dumps(doc).encode())
    shots = [
        {"id": f"t{i}", "order": i, "kind": "terminal", "label": label, "status": "failed" if failed else "ok",
         "failed": failed, "section_id": "shot_02", "source": "terminal.cast",
         "media_start_seconds": 0, "media_end_seconds": 1}
        for i, label in enumerate(shot_labels, 1)
    ]
    storage.save(f"courses/{SLUG}/demos/l1/shotlist.json", json.dumps({"shots": shots}).encode())
    return storage


def make_llm(reply: str) -> tuple[LLMClient, FakeLLM]:
    fake = FakeLLM(reply)
    return LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep), fake


RETRIEVER = LexicalResearchRetriever([ResearchSnippet("source:S1", "source", "Docker images are layered.", ("S1",))])


def test_clean_lesson_passes(tmp_path):
    result = check_accuracy(storage_with(tmp_path, script()), SLUG)
    assert result.passed and not result.findings


def test_unexecuted_command_is_major(tmp_path):
    doc = script(commands=("docker ps", "docker run hello-world"))
    result = check_accuracy(storage_with(tmp_path, doc), SLUG)
    assert not result.passed
    [f] = result.findings
    assert f.severity == "major" and "docker run hello-world" in f.message


def test_command_found_in_terminal_cast(tmp_path):
    doc = script(commands=("docker ps", "docker images"))
    storage = storage_with(tmp_path, doc)
    cast = '{"version": 2}\n[0.1, "o", "$ docker images\\r\\n"]\n'
    storage.save(f"courses/{SLUG}/demos/l1/terminal.cast", cast.encode())
    assert check_accuracy(storage, SLUG).passed


def test_failed_shot_is_blocker(tmp_path):
    result = check_accuracy(storage_with(tmp_path, script(), failed=True), SLUG)
    assert [f.severity for f in result.findings] == ["blocker"]


def test_unknown_citation_flagged(tmp_path):
    result = check_accuracy(storage_with(tmp_path, script(section_citations=("S1", "S7"))), SLUG)
    assert not result.passed
    assert any("S7" in f.message for f in result.findings)


def test_brand_claim_needs_review(tmp_path):
    doc = script()
    doc["sections"][0]["narration"] = "Desert Diamond was founded in 1998. Containers are great."
    result = check_accuracy(storage_with(tmp_path, doc), SLUG)
    assert result.passed  # minor only
    [f] = result.findings
    assert f.severity == "minor" and "needs review" in f.message


def test_llm_finding_kept_and_fabricated_quote_dropped(tmp_path):
    reply = json.dumps({"issues": [
        {"kind": "factual_error", "section": "shot_01", "quote": "lists running   containers",
         "explanation": "Fine actually, but kept for the test."},
        {"kind": "outdated", "section": "shot_01", "quote": "Docker Swarm is the default orchestrator",
         "explanation": "Not in the script."},
    ]})
    llm, fake = make_llm(reply)
    result = check_accuracy(storage_with(tmp_path, script()), SLUG, llm=llm, retriever=RETRIEVER)
    assert len(fake.calls) == 1
    assert "Docker images are layered." in json.dumps(fake.calls[0]["messages"])
    [f] = result.findings
    assert f.severity == "major" and f.message.startswith("factual_error") and f.item == "l1/shot_01"
    assert not result.passed


def test_llm_error_becomes_major_unavailable(tmp_path):
    # The review was requested but did not run: accuracy is unverified, so the gate fails.
    llm, _ = make_llm("not json at all")
    result = check_accuracy(storage_with(tmp_path, script()), SLUG, llm=llm, retriever=RETRIEVER)
    assert not result.passed
    [f] = result.findings
    assert f.severity == "major" and "accuracy review unavailable" in f.message


class BadRequestError(Exception):
    """Named like litellm.BadRequestError."""


BILLING_MSG = (
    'AnthropicException - {"type":"error","error":{"type":"invalid_request_error","message":'
    '"Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing '
    'to upgrade or purchase credits."}}'
)


class FailingLLM:
    def __init__(self, exc: Exception):
        self.exc = exc
        self.calls = 0

    async def __call__(self, **kwargs):
        self.calls += 1
        raise self.exc


def test_account_error_is_reraised_not_recorded(tmp_path):
    import pytest

    from ddi_ai.llm import LLMAccountError

    fake = FailingLLM(BadRequestError(BILLING_MSG))
    llm = LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep)
    with pytest.raises(LLMAccountError) as info:
        check_accuracy(storage_with(tmp_path, script()), SLUG, llm=llm, retriever=RETRIEVER)
    assert info.value.kind == "billing"
    assert fake.calls == 1  # never retried


# ------------------------------------------------------------ review cache

ISSUE_REPLY = json.dumps({"issues": [
    {"kind": "factual_error", "section": "shot_01", "quote": "lists running containers", "explanation": "x"},
]})


def test_unchanged_lesson_reuses_cached_review(tmp_path):
    from ddi_ai.qa.accuracy import accuracy_cache_key

    storage = storage_with(tmp_path, script())
    llm, fake = make_llm(ISSUE_REPLY)
    first = check_accuracy(storage, SLUG, llm=llm, retriever=RETRIEVER)
    assert len(fake.calls) == 1 and storage.exists(accuracy_cache_key(SLUG, "l1"))

    stats: dict[str, int] = {}
    again = check_accuracy(storage, SLUG, llm=llm, retriever=RETRIEVER, stats=stats)
    assert len(fake.calls) == 1  # cache hit: no LLM call
    assert again.findings == first.findings
    assert stats == {"total": 1, "reused": 1}


def test_changed_script_or_force_re_reviews(tmp_path):
    storage = storage_with(tmp_path, script())
    llm, fake = make_llm(ISSUE_REPLY)
    check_accuracy(storage, SLUG, llm=llm, retriever=RETRIEVER)

    revised = script()
    revised["sections"][0]["narration"] = NARRATION + " Revised."
    storage.save(f"courses/{SLUG}/scripts/l1.json", json.dumps(revised).encode())
    check_accuracy(storage, SLUG, llm=llm, retriever=RETRIEVER)
    assert len(fake.calls) == 2  # changed script: miss

    stats: dict[str, int] = {}
    check_accuracy(storage, SLUG, llm=llm, retriever=RETRIEVER, force=True, stats=stats)
    assert len(fake.calls) == 3 and stats == {"total": 1, "reused": 0}  # force: miss


def test_failed_review_is_not_cached(tmp_path):
    from ddi_ai.qa.accuracy import accuracy_cache_key

    storage = storage_with(tmp_path, script())
    bad, _ = make_llm("not json at all")
    result = check_accuracy(storage, SLUG, llm=bad, retriever=RETRIEVER)
    assert "accuracy review unavailable" in result.findings[0].message
    assert not storage.exists(accuracy_cache_key(SLUG, "l1"))

    good, fake = make_llm(json.dumps({"issues": []}))
    assert check_accuracy(storage, SLUG, llm=good, retriever=RETRIEVER).passed
    assert len(fake.calls) == 1  # retried for real, not served from a cache
