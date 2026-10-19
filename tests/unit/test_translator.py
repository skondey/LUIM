"""Translator agent + language detection (task 31.4). Fake LLM, no network."""

from __future__ import annotations

import json

import pytest

from ddi_ai.agents.translator import (
    Glossary,
    Translator,
    protect,
    quiz_key,
    restore,
    script_key,
)
from ddi_ai.config.loader import load_config
from ddi_ai.i18n import normalize_language
from ddi_ai.i18n.detect import detect_audio_language, detect_text_language
from ddi_ai.llm import LLMClient
from ddi_ai.storage.files import LocalFileStorage

KEYS_ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef", "OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}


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


def segments_in(kwargs) -> list[dict]:
    user = next(m["content"] for m in kwargs["messages"] if m["role"] == "user")
    return json.loads(user.split("## Segments\n", 1)[1].split("\n", 1)[0])


def spanish(transform=lambda t: "ES " + t):
    return lambda kwargs: json.dumps({"segments": [{"id": s["id"], "text": transform(s["text"])} for s in segments_in(kwargs)]})


def make(reply, storage=None):
    fake = FakeLLM(reply)
    llm = LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep)
    return Translator(llm, storage=storage), fake


def script(domain="software"):
    return {
        "course_slug": "docker-101", "course_title": "Docker basics", "lesson_id": "l01",
        "lesson_title": "Running containers", "domain": domain,
        "sections": [
            {"id": "shot_01", "section": "hook", "shot": "talking_head", "attrs": {"section": "hook"},
             "start_seconds": 0.0, "end_seconds": 6.0, "narration": "Run `docker run hello-world` to start.",
             "word_count": 6, "samples": [{"kind": "terminal", "code": "docker run hello-world",
                                           "commands": ["docker run hello-world"], "caption": "First container"}]},
            {"id": "shot_02", "section": "recap", "shot": "slide", "attrs": {}, "start_seconds": 6.0,
             "end_seconds": 12.0, "narration": "<!-- section: recap --> Containers are isolated.", "word_count": 3,
             "samples": []},
        ],
    }


def test_protect_restore_roundtrip_and_token_check():
    text = "Use `ls -la` here.\n$ docker ps\n<!-- section: demo -->\n```bash\necho hi\n```"
    masked, spans = protect(text)
    assert "`" not in masked and "docker ps" not in masked and "echo hi" not in masked
    assert restore(masked, spans) == text
    with pytest.raises(ValueError):
        restore(masked.replace("⟦0⟧", ""), spans)


async def test_script_translation_keeps_code_markers_and_writes_language_files(tmp_path):
    storage = LocalFileStorage(tmp_path)
    storage.save(script_key("docker-101", "l01"), json.dumps(script()).encode())
    translator, fake = make(spanish(), storage)
    result = await translator.translate_lesson("docker-101", "l01", "ES")

    doc = json.loads(storage.read_bytes(script_key("docker-101", "l01", "es")))
    s1, s2 = doc["sections"]
    assert s1["narration"] == "ES Run `docker run hello-world` to start."
    assert s2["narration"].startswith("ES <!-- section: recap -->")
    assert s1["samples"][0]["code"] == "docker run hello-world" and s1["samples"][0]["caption"] == "ES First container"
    assert (s1["id"], s1["section"], s1["start_seconds"]) == ("shot_01", "hook", 0.0)
    assert doc["language"] == "es" and doc["lesson_title"] == "ES Running containers"
    assert result.review_required is False and doc["translation"]["source_language"] == "en"
    sent = segments_in(fake.calls[0])
    assert all("docker run" not in s["text"] for s in sent)  # code never reaches the LLM
    vtt = storage.read_bytes("courses/docker-101/captions/es/l01.vtt").decode()
    assert vtt.startswith("WEBVTT") and "ES Run" in vtt


async def test_lost_tokens_keep_source_and_regulated_domain_needs_review():
    translator, _ = make(spanish(lambda t: "ES " + t.replace("⟦0⟧", "")))
    result = await translator.translate_script(script(domain="law"), "es")
    assert result.document["sections"][0]["narration"] == "Run `docker run hello-world` to start."
    assert any("not preserved" in w for w in result.warnings)
    assert result.review_required and "law" in result.review_reason


async def test_quiz_text_translated_ids_and_code_untouched_glossary_checked(tmp_path):
    storage = LocalFileStorage(tmp_path)
    quiz = {
        "id": "l01-quiz", "title": "Docker check",
        "questions": [{"id": "q1", "type": "code_output", "prompt": "What does Docker print?",
                       "code": "docker run hello-world",
                       "options": [{"id": "a", "text": "Hello"}, {"id": "b", "text": "Nothing"}],
                       "explanation": "It greets you.", "learning_outcome_ids": ["lo1"]}],
    }
    storage.save(quiz_key("docker-101", "l01-quiz"), json.dumps(quiz).encode())
    storage.save("courses/docker-101/glossary.json", json.dumps({"do_not_translate": ["Docker"]}).encode())
    translator, _ = make(spanish(lambda t: "ES " + t.replace("Docker", "Estibador")), storage)
    result = await translator.translate_quiz_file("docker-101", "l01-quiz", "es")

    doc = json.loads(storage.read_bytes(quiz_key("docker-101", "l01-quiz", "es")))
    q = doc["questions"][0]
    assert q["prompt"].startswith("ES ") and q["options"][1]["text"] == "ES Nothing"
    assert q["code"] == "docker run hello-world" and q["id"] == "q1" and q["learning_outcome_ids"] == ["lo1"]
    assert any("do-not-translate term 'Docker'" in w for w in result.warnings)


async def test_same_language_makes_no_llm_call():
    translator, fake = make(spanish())
    out, warnings = await translator.translate_texts({"a": "Hello"}, "en", glossary=Glossary())
    assert out == {"a": "Hello"} and warnings == [] and fake.calls == []


def test_language_codes_and_text_detection():
    assert normalize_language("pt-BR") == "pt" and normalize_language("zh") == "zh-cn"
    es = detect_text_language("El contenedor se ejecuta en la máquina y los datos no se pierden", use_langdetect=False)
    assert es is not None and es.language == "es"
    assert detect_text_language("Контейнеры изолированы друг от друга", use_langdetect=False).language == "ru"
    assert detect_text_language("コンテナを起動します", use_langdetect=False).language == "ja"
    assert detect_text_language("   ") is None


def test_audio_language_prefers_transcriber_language():
    class LangID:
        def detect_language(self, audio):
            return ("de", 0.97)

        def transcribe(self, audio, *, language=None):  # pragma: no cover - not reached
            raise AssertionError

    class TextOnly:
        def transcribe(self, audio, *, language=None):
            return "Le conteneur est isolé et les données sont dans un volume pour le projet"

    guess = detect_audio_language(object(), LangID())
    assert (guess.language, guess.method) == ("de", "transcriber")
    fallback = detect_audio_language(object(), TextOnly())
    assert fallback is not None and fallback.language == "fr"
