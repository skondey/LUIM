"""Unit tests for the Knowledge_Base loader (task 14.1; Req 25.1, 25.2, 25.3). No DB, no network."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from ddi_ai.assistant.kb import (
    KB_FILTERS,
    KB_SOURCE_TYPE,
    KBEntryError,
    KnowledgeBase,
    build_knowledge_base,
    index_knowledge_base,
    kb_chunks,
    legal_entries,
    load_knowledge_base,
    load_markdown_entries,
    parse_entry,
    plan_entries,
)
from ddi_ai.billing.plans import load_plans
from ddi_ai.config.schema import LegalDocument
from ddi_ai.rag.chunker import HashingEmbedder, TextChunker, WordTokenCounter
from ddi_ai.rag.store import IndexResult, InMemoryRAGStore

PLANS_CFG = [
    {"id": "pro-monthly", "type": "subscription", "name": "Pro", "price": "19.00", "currency": "USD",
     "period_months": 1, "credits": 500},
    {"id": "pack-100", "type": "credit_pack", "name": "100 Credits", "price": "9.5", "currency": "EUR",
     "credits": 100},
    {"id": "broken", "type": "subscription", "name": "Broken", "price": "-1", "currency": "USD"},
]


def md(front: str, body: str = "Some entry text.") -> str:
    return f"---\n{front}\n---\n{body}\n"


def write(directory: Path, name: str, text: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def small_chunker() -> TextChunker:
    return TextChunker(40, 5, counter=WordTokenCounter())


# ---------------------------------------------------------------- parsing


def test_parse_entry_reads_front_matter_and_body():
    entry = parse_entry(md("id: getting-started\ntitle: Getting started\nroute: /programs/new", "Hello."), "a.md")
    assert (entry.id, entry.title, entry.route, entry.body) == ("getting-started", "Getting started", "/programs/new", "Hello.")
    assert entry.source == "file" and entry.path == "a.md"


def test_parse_entry_route_is_optional_and_bom_is_ignored():
    entry = parse_entry("\ufeff" + md("id: faq\ntitle: FAQ"), "faq.md")
    assert entry.route is None and entry.id == "faq"


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("No front matter here.\n", "missing front matter"),
        ("---\nid: a\ntitle: A\nbody without closing fence\n", "missing front matter"),
        (md("id: [unclosed\ntitle: A"), "not valid YAML"),
        (md("- just\n- a list"), "key: value pairs"),
        (md("title: A"), "id is required"),
        (md("id: 2024\ntitle: A"), "id must be text"),
        (md("id: plan:pro\ntitle: A"), "reserved for generated"),
        (md("id: Has Space\ntitle: A"), "lower-case letters"),
        (md("id: a\ntitle: '  '"), "title is required"),
        (md("id: a\ntitle: A\nroute: https://evil.example/x"), "in-app path"),
        (md("id: a\ntitle: A\nroute: //evil.example"), "in-app path"),
        (md("id: a\ntitle: A\nprice: 5"), "unknown front-matter key(s): price"),
        (md("id: a\ntitle: A", "   "), "body is empty"),
    ],
)
def test_parse_entry_rejects_invalid_entries_with_clear_errors(text, fragment):
    with pytest.raises(KBEntryError) as info:
        parse_entry(text, "bad.md")
    assert fragment in str(info.value)
    assert "bad.md" in str(info.value)


def test_parse_entry_reports_every_reason_at_once():
    with pytest.raises(KBEntryError) as info:
        parse_entry(md("id: BAD\nextra: 1", ""), "x.md")
    reasons = " | ".join(info.value.reasons)
    assert "lower-case" in reasons and "title is required" in reasons
    assert "unknown" in reasons and "body is empty" in reasons
    assert info.value.entry_id == "BAD"


def test_load_markdown_entries_skips_readme_and_rejects_bad_and_duplicate_files(tmp_path):
    kb_dir = tmp_path / "knowledge_base"
    write(kb_dir, "README.md", "# not an entry")
    write(kb_dir, "good.md", md("id: good\ntitle: Good"))
    write(kb_dir, "bad.md", md("title: No id"))
    write(kb_dir, "dup1.md", md("id: same\ntitle: One"))
    write(kb_dir, "dup2.md", md("id: same\ntitle: Two"))
    write(kb_dir / "nested", "deep.md", md("id: deep\ntitle: Deep"))

    entries, errors = load_markdown_entries(kb_dir)

    assert [e.id for e in entries] == ["good"]
    messages = [e.message for e in errors]
    assert any("bad.md" in m and "id is required" in m for m in messages)
    assert sum("used by more than one file (dup1.md, dup2.md)" in m for m in messages) == 2


def test_missing_directory_is_reported(tmp_path):
    entries, errors = load_markdown_entries(tmp_path / "nope")
    assert entries == [] and "not found" in errors[0].message


# ---------------------------------------------------------- generated entries


def test_plan_entries_come_from_valid_plans_with_exact_values(tmp_path):
    valid, rejected = load_plans(PLANS_CFG)
    assert [r.plan_id for r in rejected] == ["broken"]

    kb = build_knowledge_base(tmp_path / "empty", plans=valid)

    assert "plan:pro-monthly" in kb and "plan:pack-100" in kb
    assert "plan:broken" not in kb
    pro = kb.get("plan:pro-monthly")
    assert pro is not None and pro.source == "plan" and pro.route == "/pricing"
    assert "Price: 19.00 USD" in pro.body and "Credits: 500" in pro.body
    assert "every 1 month" in pro.body
    assert pro.facts == {
        "plan_id": "pro-monthly", "name": "Pro", "type": "subscription",
        "price": "19.00", "currency": "USD", "period_months": "1", "credits": "500",
    }
    pack = kb.get("plan:pack-100")
    assert pack is not None and pack.facts["price"] == "9.5"  # configured text, not reformatted
    assert "period_months" not in pack.facts


def test_plan_entries_empty_when_no_plans():
    assert plan_entries([]) == []


def test_legal_entries_use_the_version_in_effect(tmp_path):
    write(tmp_path / "legal", "terms_v1.md", "Old terms.")
    write(tmp_path / "legal", "terms_v2.md", "---\ntitle: ignored\n---\nCurrent terms.")
    write(tmp_path / "legal", "terms_v3.md", "Future terms.")
    docs = [
        LegalDocument(type="terms", version="1", effective_date=date(2024, 1, 1), path="legal/terms_v1.md"),
        LegalDocument(type="terms", version="2", effective_date=date(2025, 1, 1), path="legal/terms_v2.md"),
        LegalDocument(type="terms", version="3", effective_date=date(2030, 1, 1), path="legal/terms_v3.md"),
        LegalDocument(type="privacy", version="1", effective_date=date(2024, 1, 1), path="legal/missing.md"),
    ]

    entries, errors = legal_entries(docs, root=tmp_path, today=date(2025, 6, 1))

    assert [e.id for e in entries] == ["legal:terms"]
    terms = entries[0]
    assert terms.route == "/legal/terms" and terms.facts["version"] == "2"
    assert "Current terms." in terms.body and "Effective date: 2025-01-01" in terms.body
    assert "Old terms." not in terms.body and "ignored" not in terms.body
    assert len(errors) == 1 and errors[0].entry_id == "legal:privacy" and "missing.md" in errors[0].message


def test_load_knowledge_base_from_config(tmp_path):
    write(tmp_path / "kb", "faq.md", md("id: faq\ntitle: FAQ"))
    cfg = SimpleNamespace(
        assistant=SimpleNamespace(knowledge_base_path=lambda root: root / "kb"),
        billing=SimpleNamespace(plans=PLANS_CFG),
        legal=SimpleNamespace(documents=None),
    )
    kb = load_knowledge_base(cfg, root=tmp_path)
    assert kb.ids == {"faq", "plan:pro-monthly", "plan:pack-100"}
    assert kb.errors == ()


def test_knowledge_base_rejects_duplicate_ids_and_tracks_current_versions():
    entry = parse_entry(md("id: a\ntitle: A"), "a.md")
    with pytest.raises(ValueError):
        KnowledgeBase((entry, entry))
    kb = KnowledgeBase((entry,))
    assert kb.is_current({"kb_id": "a", "kb_digest": entry.digest})
    edited = parse_entry(md("id: a\ntitle: A", "Changed text."), "a.md")
    assert not KnowledgeBase((edited,)).is_current({"kb_id": "a", "kb_digest": entry.digest})
    assert not kb.is_current({"kb_id": "gone", "kb_digest": entry.digest})


# ---------------------------------------------------------------- indexing


class FakeStore:
    """Records what the loader hands to RAGStore.index."""

    def __init__(self) -> None:
        self.calls: list[list] = []

    async def index(self, chunks):
        self.calls.append(list(chunks))
        return IndexResult(added=len(chunks), skipped=0)


def sample_kb(tmp_path: Path) -> KnowledgeBase:
    write(tmp_path / "kb", "voice.md", md("id: voice-studio\ntitle: Voice studio\nroute: /voice", "Record a voice sample."))
    valid, _ = load_plans(PLANS_CFG)
    return build_knowledge_base(tmp_path / "kb", plans=valid)


async def test_index_hands_kb_chunks_to_the_rag_store(tmp_path):
    kb = sample_kb(tmp_path)
    store = FakeStore()

    result = await index_knowledge_base(store, kb, small_chunker())

    assert len(store.calls) == 1 and result.added == len(store.calls[0])
    chunks = store.calls[0]
    assert {c.metadata["kb_id"] for c in chunks} == kb.ids
    for chunk in chunks:
        assert chunk.doc_type == KB_SOURCE_TYPE == "kb"  # stored as documents.source_type
        assert chunk.course_slug == ""  # no course -> course_id NULL in the pgvector store
        assert kb.is_current(chunk.metadata)
    voice = next(c for c in chunks if c.metadata["kb_id"] == "voice-studio")
    assert voice.metadata["route"] == "/voice" and voice.metadata["title"] == "Voice studio"


async def test_index_into_rag_store_is_searchable_and_idempotent(tmp_path):
    kb = sample_kb(tmp_path)
    store = InMemoryRAGStore(HashingEmbedder(256))

    first = await index_knowledge_base(store, kb, small_chunker())
    again = await index_knowledge_base(store, kb, small_chunker())

    assert first.added == len(kb_chunks(kb, small_chunker())) and again.added == 0
    hits = await store.search("record a voice sample", k=2, filters=KB_FILTERS)
    assert hits and hits[0].meta("kb_id") == "voice-studio"
    assert await store.count({"doc_type": "kb"}) == first.added


async def test_editing_an_entry_indexes_fresh_chunks(tmp_path):
    kb = sample_kb(tmp_path)
    store = InMemoryRAGStore(HashingEmbedder(256))
    await index_knowledge_base(store, kb, small_chunker())

    write(tmp_path / "kb", "voice.md", md("id: voice-studio\ntitle: Voice studio", "Upload a new recording."))
    edited = build_knowledge_base(tmp_path / "kb")
    result = await index_knowledge_base(store, edited, small_chunker())

    assert result.added >= 1
    hits = await store.search("voice studio recording", k=10, filters=KB_FILTERS)
    current = [h for h in hits if edited.is_current(h.metadata)]
    assert current and all("Upload a new recording." in h.text for h in current)
