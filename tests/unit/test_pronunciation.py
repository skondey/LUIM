"""Pronunciation dictionary (task 13.2): word boundaries, case rules, code skipping, course overrides."""

from __future__ import annotations

import json

import pytest

from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.voice_engine.pronunciation import PronunciationDictionary, course_dictionary_key


@pytest.fixture(scope="module")
def default() -> PronunciationDictionary:
    return PronunciationDictionary.default()


def test_default_dictionary_is_seeded(default):
    for term in ("kubectl", "nginx", "PostgreSQL", "YAML", "sudo", "JSON", "SQL", "GUI", "Linux",
                 "certiorari", "habeas corpus", "Varroa"):
        assert term in default, term


def test_replaces_terms_in_prose(default):
    assert default.apply("Run kubectl and Nginx.") == "Run cube control and engine X."
    assert default.apply("Install PostgreSQL, then postgresql again.") == (
        "Install post-gress Q L, then post-gress Q L again."
    )
    assert default.apply("The court granted certiorari.") == "The court granted sir-shee-oh-RAIR-ee."
    assert default.apply("A writ of habeas\ncorpus; Varroa mites.") == (
        "A writ of HAY-bee-us KOR-pus; vuh-ROH-uh mites."
    )


def test_whole_words_only(default):
    for text in ("edit nginx.conf", "/usr/sbin/nginx", "mynginx", "nginx_module", "kubectl-neat", "sudoers"):
        assert default.apply(text) == text, text
    assert default.apply("(nginx)") == "(engine X)"
    assert default.apply("**sudo**") == "**soo-doo**"


def test_case_aware_matching(default):
    # Uppercase terms are case-sensitive; lowercase terms match any case.
    assert default.apply("SQL vs sql") == "S Q L vs sql"
    assert default.apply("YAML or Yaml") == "yammel or Yaml"
    assert default.apply("KUBECTL") == "cube control"


def test_code_is_skipped(default):
    text = (
        "Use `kubectl get pods` then kubectl.\n"
        "```bash\n"
        "sudo nginx -t\n"
        "```\n"
        "Now sudo restart and check <phoneme ph=\"nginx\">nginx</phoneme>."
    )
    expected = (
        "Use `kubectl get pods` then cube control.\n"
        "```bash\n"
        "sudo nginx -t\n"
        "```\n"
        "Now soo-doo restart and check <phoneme ph=\"nginx\">engine X</phoneme>."
    )
    assert default.apply(text) == expected


def test_unclosed_fence_protects_rest(default):
    text = "kubectl\n~~~\nkubectl apply -f x.yaml\n"
    assert default.apply(text) == "cube control\n~~~\nkubectl apply -f x.yaml\n"


def test_longest_term_wins_and_explicit_case_flag():
    d = PronunciationDictionary({"habeas": "X", "habeas corpus": "Y", "Foo": {"say": "fu", "case_sensitive": False}})
    assert d.apply("habeas corpus and habeas") == "Y and X"
    assert d.apply("foo FOO Foo") == "fu fu fu"


def test_invalid_entries_rejected():
    with pytest.raises(ValueError):
        PronunciationDictionary({"kubectl": ""})
    with pytest.raises(ValueError):
        PronunciationDictionary({"kubectl": {"say": "x", "speed": 2}})
    with pytest.raises(ValueError, match="invalid pronunciation JSON"):
        PronunciationDictionary.from_json("{not json")


def test_course_override_merges_over_global(tmp_path, default):
    storage = LocalFileStorage(tmp_path)
    storage.save(
        course_dictionary_key("docker-basics"),
        json.dumps({"entries": {"Nginx": "N jinx", "kubectl": None, "Dockerfile": "docker file"}}).encode(),
    )
    course = PronunciationDictionary.for_course(storage, "docker-basics")
    assert course.apply("nginx, kubectl, Dockerfile, sudo") == "N jinx, kubectl, docker file, soo-doo"
    assert "kubectl" in default  # global dictionary unchanged


def test_course_override_flat_format_and_missing_file(tmp_path, default):
    storage = LocalFileStorage(tmp_path)
    assert len(PronunciationDictionary.for_course(storage, "no-file")) == len(default)
    storage.save("courses/bees/pronunciation.json", b'{"Varroa": "VAR-oh-uh"}')
    assert PronunciationDictionary.for_course(storage, "bees").apply("Varroa") == "VAR-oh-uh"


@pytest.mark.parametrize("slug", ["", "../etc", "a/b", ".hidden"])
def test_invalid_course_slug(slug):
    with pytest.raises(ValueError, match="invalid course slug"):
        course_dictionary_key(slug)


def test_round_trip(default):
    again = PronunciationDictionary.from_json(json.dumps(default.to_dict()))
    assert [(e.term, e.say, e.case_sensitive) for e in again.entries] == [
        (e.term, e.say, e.case_sensitive) for e in default.entries
    ]
