"""Domain profiles and program classification (Req 3.4: any domain; Req 6.7: review flags)."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ddi_ai.agents.domains import (
    PROFILES,
    REVIEW_REASON,
    classify_program,
    is_preferred_source,
    profile_for,
    queries_for,
)
from ddi_ai.agents.research_models import DOMAINS


@pytest.mark.parametrize(
    ("program", "expected"),
    [
        ("Food Science", "science"),
        ("Civil Engineering", "engineering"),
        ("Computer Engineering", "engineering"),
        ("Mechanical Engineering", "engineering"),
        ("Contract Law", "law"),
        ("Business Law", "law"),
        ("Philosophy", "humanities"),
        ("Docker", "software"),
        ("Python", "software"),
        ("Software Engineering", "software"),
        ("AWS Cloud", "cloud"),
        ("Cybersecurity", "security"),
        ("Psychology", "psychology"),
        ("Mental Health First Steps", "psychology"),
        ("Calculus I", "mathematics"),
        ("Small Business Marketing", "business"),
        ("Personal Finance", "finance"),
        ("Nursing Fundamentals", "health"),
        ("Data Science", "data"),
        ("Spanish for Beginners", "language"),
        ("Welding", "trades"),
        ("Diamond Grading", "gemology"),
        ("  contract   LAW ", "law"),
        # Desert Diamond's curated IT titles: compound phrases beat bare "engineering".
        ("DevOps Engineering (Docker, K8, and Jenkins)", "software"),
        ("System Engineering (Windows, Linux and Unix)", "software"),
        ("Cloud System Engineering (AWS and AI)", "cloud"),
        ("Information Technology (AWS, DevOps, Networking, Windows, Linux, and AI)", "software"),
        ("Cyber Security Protection and Monitoring", "security"),
        ("Site Reliability Engineering", "software"),
        ("Data Engineering", "data"),
        ("Building Engineering", "engineering"),
    ],
)
def test_classify_examples(program, expected):
    assert classify_program(program) == expected


@pytest.mark.parametrize("program", ["", "   ", "Underwater Basket Weaving", "Xyzzy"])
def test_unknown_program_is_other(program):
    assert classify_program(program) == "other"


def test_keywords_match_whole_words_only():
    # "art" must not match inside "start"; "ai" not inside "mail".
    assert classify_program("Getting Started") == "other"
    assert classify_program("Email Etiquette") == "other"


def test_every_domain_has_a_profile_with_templates():
    assert set(PROFILES) == set(DOMAINS)
    for domain, profile in PROFILES.items():
        assert profile.domain == domain
        assert 4 <= len(profile.query_templates) <= 6, domain
        assert all("{p}" in t for t in profile.query_templates), domain
        assert profile.preferred_source_hints, domain
        assert profile.practice_style, domain
        if domain != "other":
            assert profile.keywords, domain


def test_keywords_are_unique_across_domains():
    owner: dict[str, str] = {}
    for domain, profile in PROFILES.items():
        for kw in profile.keywords:
            assert kw not in owner, f"{kw!r} in both {owner.get(kw)} and {domain}"
            owner[kw] = domain


def test_review_required_domains():
    for domain in ("law", "health", "psychology", "finance"):
        profile = profile_for(domain)
        assert profile.review_required
        assert REVIEW_REASON in (profile.review_reason or "")
    for domain in ("software", "mathematics", "humanities", "business"):
        assert not profile_for(domain).review_required


def test_practice_styles():
    assert profile_for("software").practice_style == "sandbox"
    assert profile_for("law").practice_style == "case_analysis"
    assert profile_for("mathematics").practice_style == "problem_sets"
    assert profile_for("humanities").practice_style == "essay_discussion"


def test_profile_for_unknown_raises():
    with pytest.raises(ValueError, match="unknown domain"):
        profile_for("astrology")


def test_queries_for_formatting():
    assert queries_for("Docker") == [
        "Docker official documentation",
        "Docker getting started guide",
        "Docker core concepts",
        "Docker tutorial",
    ]
    law = queries_for("Contract Law")
    assert law[:2] == ["Contract Law principles overview", "Contract Law key cases and doctrines"]
    assert queries_for("Contract Law", "humanities")[0] == "Contract Law introduction"
    assert all("{p}" not in q for q in queries_for(" Food Science "))
    assert queries_for(" Food Science ")[0] == "Food Science fundamentals"


@pytest.mark.parametrize(
    ("url", "preferred"),
    [
        ("https://ocw.mit.edu/courses/18-01", True),
        ("https://www.stanford.edu/class/x", True),
        ("https://unimelb.edu.au/law", True),
        ("https://www.education.com/blog", False),
        ("https://www.law.cornell.edu/wex/contract", True),
        ("https://cornell.edu.example.com/", False),
        ("https://medium.com/@someone/contract-law", False),
    ],
)
def test_is_preferred_source_law_hints(url, preferred):
    assert is_preferred_source(url, profile_for("law").preferred_source_hints) is preferred


def test_is_preferred_source_software_hints():
    hints = profile_for("software").preferred_source_hints
    assert is_preferred_source("https://docs.docker.com/get-started/", hints)
    assert is_preferred_source("https://kubernetes.io/docs/concepts/", hints)
    assert not is_preferred_source("https://someblog.dev/docker-tips", hints)
    assert not is_preferred_source("not a url", hints)


@given(st.text(max_size=60))
def test_classify_is_total_and_deterministic(name):
    """Any text classifies to a known domain, and the same text always gives the same answer."""
    first = classify_program(name)
    assert first in DOMAINS
    assert classify_program(name) == first
