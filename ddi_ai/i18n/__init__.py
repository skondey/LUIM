"""Multi-language support (task 31.4, Req 7.x / 9.9).

* :mod:`ddi_ai.i18n.detect` - language of uploaded audio and of text.
* :mod:`ddi_ai.agents.translator` - translates lesson scripts and quizzes.

Language codes are lower-case ISO 639-1, plus ``zh-cn`` (XTTS-v2 naming).
"""

from __future__ import annotations

LANGUAGE_NAMES: dict[str, str] = {
    "en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian",
    "pt": "Portuguese", "nl": "Dutch", "pl": "Polish", "tr": "Turkish", "ru": "Russian",
    "cs": "Czech", "ar": "Arabic", "zh-cn": "Chinese (Simplified)", "ja": "Japanese",
    "hu": "Hungarian", "ko": "Korean", "hi": "Hindi", "el": "Greek", "he": "Hebrew",
}
SUPPORTED_LANGUAGES: tuple[str, ...] = tuple(LANGUAGE_NAMES)
_ALIASES = {"zh": "zh-cn", "zh-hans": "zh-cn", "zh_cn": "zh-cn", "iw": "he"}


def normalize_language(code: str) -> str:
    """``"ES"`` -> ``"es"``, ``"pt-BR"`` -> ``"pt"``, ``"zh"`` -> ``"zh-cn"``. Unknown codes raise ValueError."""
    key = (code or "").strip().lower().replace("_", "-")
    key = _ALIASES.get(key, key)
    if key not in LANGUAGE_NAMES and "-" in key:
        key = _ALIASES.get(key.split("-", 1)[0], key.split("-", 1)[0])
    if key not in LANGUAGE_NAMES:
        raise ValueError(f"unsupported language code: {code!r}")
    return key


def language_name(code: str) -> str:
    return LANGUAGE_NAMES[normalize_language(code)]


__all__ = ["LANGUAGE_NAMES", "SUPPORTED_LANGUAGES", "language_name", "normalize_language"]
