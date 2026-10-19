"""Language detection for uploaded audio and text (task 31.4).

Audio: a :class:`~ddi_ai.voice_engine.quality.Transcriber` is used. When it
exposes language identification (``detect_language(audio) -> (code, prob)``
or a ``last_language`` / ``last_language_probability`` attribute set by
``transcribe``) that answer wins; otherwise the transcript goes through
:func:`detect_text_language`.

Text: the optional ``langdetect`` package when installed, else a
dependency-free heuristic (Unicode script ranges + stopword counts).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ddi_ai.i18n import normalize_language

_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)

# Small stopword sets; enough to separate Latin-script languages on a paragraph.
_STOPWORDS: dict[str, frozenset[str]] = {
    "en": frozenset("the and is are of to in that it with for this you on be was not have".split()),
    "es": frozenset("el la los las de que y en un una es por con para no se del al como".split()),
    "fr": frozenset("le la les de des et est un une que en du pour pas dans sur au avec ce".split()),
    "de": frozenset("der die das und ist nicht ein eine zu den mit von im auf sich dem des".split()),
    "it": frozenset("il lo la gli le di che e un una per non con del della sono nel alla".split()),
    "pt": frozenset("o a os as de que e um uma para com não do da em no na por se".split()),
    "nl": frozenset("de het een en van is dat niet op te zijn met voor ik je".split()),
    "pl": frozenset("i w nie na się to z że jest do jak co ale po".split()),
    "tr": frozenset("ve bir bu da de için ile ne çok gibi daha olan".split()),
    "cs": frozenset("a je se na že to v s jsou pro jako ale".split()),
    "hu": frozenset("a az és hogy nem egy is van meg de csak".split()),
}

_SCRIPTS: tuple[tuple[str, str], ...] = (
    ("ja", r"[\u3040-\u30ff]"),  # kana before CJK: Japanese also uses kanji
    ("ko", r"[\uac00-\ud7af]"),
    ("zh-cn", r"[\u4e00-\u9fff]"),
    ("ru", r"[\u0400-\u04ff]"),
    ("ar", r"[\u0600-\u06ff]"),
    ("he", r"[\u0590-\u05ff]"),
    ("hi", r"[\u0900-\u097f]"),
    ("el", r"[\u0370-\u03ff]"),
)


@dataclass(frozen=True)
class LanguageGuess:
    language: str
    confidence: float  # 0..1
    method: str  # transcriber | langdetect | script | stopwords


def _langdetect(text: str) -> LanguageGuess | None:
    try:
        from langdetect import DetectorFactory, detect_langs  # type: ignore[import-not-found]
    except ImportError:
        return None
    DetectorFactory.seed = 0  # deterministic
    try:
        best = detect_langs(text)[0]
        return LanguageGuess(normalize_language(best.lang), round(float(best.prob), 3), "langdetect")
    except Exception:  # noqa: BLE001 - LangDetectException / unsupported code
        return None


def heuristic_text_language(text: str) -> LanguageGuess | None:
    """Script ranges for non-Latin scripts, stopword counts for Latin ones."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return None
    for code, pattern in _SCRIPTS:
        hits = len(re.findall(pattern, text))
        if hits / len(letters) >= 0.3:
            return LanguageGuess(code, round(min(1.0, hits / len(letters)), 3), "script")
    words = [w.lower() for w in _WORD.findall(text)]
    if not words:
        return None
    scores = {code: sum(w in stops for w in words) for code, stops in _STOPWORDS.items()}
    best = max(scores, key=scores.__getitem__)
    total = sum(scores.values())
    if scores[best] == 0:
        return None
    return LanguageGuess(best, round(scores[best] / total, 3), "stopwords")


def detect_text_language(text: str, *, use_langdetect: bool = True) -> LanguageGuess | None:
    """Best guess for ``text`` or None when there is nothing to go on."""
    text = (text or "").strip()
    if not text:
        return None
    if use_langdetect:
        guess = _langdetect(text)
        if guess is not None:
            return guess
    return heuristic_text_language(text)


def detect_audio_language(audio: Any, transcriber: Any) -> LanguageGuess | None:
    """Language of ``audio`` (an AudioBuffer) via ``transcriber``; transcript heuristic as fallback."""
    detect = getattr(transcriber, "detect_language", None)
    if callable(detect):
        result = detect(audio)
        if result:
            code, prob = result if isinstance(result, tuple) else (result, 1.0)
            try:
                return LanguageGuess(normalize_language(str(code)), round(float(prob), 3), "transcriber")
            except ValueError:
                pass
    transcript = transcriber.transcribe(audio, language=None)
    code = getattr(transcriber, "last_language", None)
    if code:
        try:
            prob = float(getattr(transcriber, "last_language_probability", 1.0) or 1.0)
            return LanguageGuess(normalize_language(str(code)), round(prob, 3), "transcriber")
        except ValueError:
            pass
    return detect_text_language(transcript)
