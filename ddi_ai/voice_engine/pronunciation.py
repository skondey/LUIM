"""Pronunciation dictionary applied to narration text before synthesis (Req 9.7, 10.4).

Maps written terms to spoken forms ("kubectl" -> "cube control"). Rules:

* **Whole words only**: ``nginx`` matches in "use nginx." but not in
  ``nginx.conf``, ``/usr/sbin/nginx`` or ``mynginx``. Multi-word terms
  ("habeas corpus") match across any whitespace.
* **Case-aware**: a term with an uppercase letter (``SQL``, ``YAML``) matches
  that exact case; an all-lowercase term (``kubectl``) matches any case. An
  entry may override this with ``"case_sensitive": true/false``.
* **Longest term wins** where terms overlap.
* **Code is never touched**: fenced blocks (```` ``` ```` / ``~~~``), inline
  ``code`` and SSML/HTML tags are skipped.

The global dictionary ships in ``ddi_ai/voice_engine/data/pronunciation.json``.
A course can override it with ``courses/<slug>/pronunciation.json`` in file
storage; course entries replace global ones with the same term (compared
case-insensitively, keeping the global case rule unless ``case_sensitive`` is
given) and ``null`` removes a global term.

JSON format (``entries`` wrapper optional for course files)::

    {"version": 1, "entries": {"kubectl": "cube control",
                               "PostgreSQL": {"say": "post-gress Q L", "case_sensitive": false}}}
"""

from __future__ import annotations

import bisect
import functools
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from ddi_ai.storage.files import FileStorage

GLOBAL_DICTIONARY_RESOURCE = "data/pronunciation.json"
COURSE_DICTIONARY_NAME = "pronunciation.json"
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# Regions never rewritten: fenced code blocks, inline code, SSML/HTML tags.
_PROTECTED = re.compile(
    r"(?ms:^[ \t]*(?P<fence>`{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]*(?P=fence)[`~]*[ \t]*$|\Z))"
    r"|(?P<tick>`+)[^\n]+?(?P=tick)"
    r"|</?[A-Za-z][^<>]*>"
)
# Not preceded by a word char, '.', '/', '\' or '-'; not followed by a word char,
# '/', '\', '-' or ".<word char>" (so "nginx." matches but "nginx.conf" does not).
_BEFORE = r"(?<![\w./\\-])"
_AFTER = r"(?![\w/\\-]|\.\w)"


def _norm(term: str) -> str:
    return " ".join(term.split()).casefold()


@dataclass(frozen=True)
class PronunciationEntry:
    term: str
    say: str
    case_sensitive: bool

    @classmethod
    def parse(cls, term: str, value: Any) -> PronunciationEntry:
        term = " ".join(str(term).split())
        if not term:
            raise ValueError("pronunciation term must not be empty")
        explicit: bool | None = None
        if isinstance(value, Mapping):
            unknown = set(value) - {"say", "case_sensitive"}
            if unknown:
                raise ValueError(f"pronunciation entry {term!r} has unknown keys {sorted(unknown)}")
            say, explicit = value.get("say"), value.get("case_sensitive")
            if explicit is not None and not isinstance(explicit, bool):
                raise ValueError(f"pronunciation entry {term!r}: case_sensitive must be true or false")
        else:
            say = value
        if not isinstance(say, str) or not say.strip():
            raise ValueError(f"pronunciation entry {term!r} needs a non-empty spoken form")
        case_sensitive = explicit if explicit is not None else any(c.isupper() for c in term)
        return cls(term=term, say=say.strip(), case_sensitive=case_sensitive)

    def pattern(self) -> str:
        body = r"\s+".join(re.escape(word) for word in self.term.split())
        return body if self.case_sensitive else f"(?i:{body})"


def _raw_entries(data: Mapping[str, Any]) -> Mapping[str, Any]:
    if "entries" in data:
        entries = data["entries"]
        if not isinstance(entries, Mapping):
            raise ValueError("pronunciation 'entries' must be an object")
        return entries
    return {k: v for k, v in data.items() if not k.startswith("_") and k != "version"}


def _parse_json(data: str | bytes | Mapping[str, Any], source: str) -> Mapping[str, Any]:
    if isinstance(data, Mapping):
        return _raw_entries(data)
    try:
        parsed = json.loads(data)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid pronunciation JSON in {source}: {exc}") from exc
    if not isinstance(parsed, Mapping):
        raise ValueError(f"pronunciation file {source} must contain a JSON object")
    return _raw_entries(parsed)


@functools.lru_cache(maxsize=1)
def _global_raw() -> str:
    return resources.files("ddi_ai.voice_engine").joinpath(GLOBAL_DICTIONARY_RESOURCE).read_text("utf-8")


def course_dictionary_key(slug: str) -> str:
    """Storage key of a course's override file: ``courses/<slug>/pronunciation.json``."""
    if not isinstance(slug, str) or not _SLUG.match(slug) or ".." in slug:
        raise ValueError(f"invalid course slug {slug!r}")
    return f"courses/{slug}/{COURSE_DICTIONARY_NAME}"


class PronunciationDictionary:
    """Immutable term -> spoken-form mapping. :meth:`merged` returns a new dictionary."""

    def __init__(self, entries: Mapping[str, Any] | Iterable[PronunciationEntry] = ()) -> None:
        parsed: dict[str, PronunciationEntry] = {}
        items = entries.items() if isinstance(entries, Mapping) else ((e.term, e) for e in entries)
        for term, value in items:
            if value is None:
                continue  # null only means "remove" in overrides
            entry = value if isinstance(value, PronunciationEntry) else PronunciationEntry.parse(term, value)
            parsed[_norm(entry.term)] = entry
        self._entries = parsed
        self._regex: re.Pattern[str] | None = None

    # -- construction --------------------------------------------------------

    @classmethod
    def from_json(cls, data: str | bytes | Mapping[str, Any], *, source: str = "<json>") -> PronunciationDictionary:
        return cls(_parse_json(data, source))

    @classmethod
    def load(cls, path: str | Path) -> PronunciationDictionary:
        p = Path(path)
        return cls.from_json(p.read_text("utf-8"), source=str(p))

    @classmethod
    def default(cls) -> PronunciationDictionary:
        """The global dictionary bundled with the package."""
        return cls.from_json(_global_raw(), source=GLOBAL_DICTIONARY_RESOURCE)

    def merged(self, overrides: Mapping[str, Any]) -> PronunciationDictionary:
        """Copy with ``overrides`` applied: same term (case-insensitive) replaces, ``None`` removes."""
        result = dict(self._entries)
        for term, value in overrides.items():
            key = _norm(str(term))
            if value is None:
                result.pop(key, None)
                continue
            entry = PronunciationEntry.parse(term, value)
            existing = result.get(key)
            explicit = isinstance(value, Mapping) and value.get("case_sensitive") is not None
            if existing is not None and not explicit:
                # Overriding only the spoken form keeps the global matching rule
                # ("Nginx": "..." still matches "nginx" if the global entry did).
                entry = PronunciationEntry(entry.term, entry.say, existing.case_sensitive)
            result[key] = entry
        return PronunciationDictionary(result.values())

    @classmethod
    def for_course(
        cls, storage: FileStorage, slug: str, *, base: PronunciationDictionary | None = None
    ) -> PronunciationDictionary:
        """Global (or ``base``) dictionary with ``courses/<slug>/pronunciation.json`` merged on top."""
        base = base if base is not None else cls.default()
        key = course_dictionary_key(slug)
        if not storage.exists(key):
            return base
        return base.merged(_parse_json(storage.read_bytes(key), key))

    # -- queries -------------------------------------------------------------

    @property
    def entries(self) -> list[PronunciationEntry]:
        return sorted(self._entries.values(), key=lambda e: e.term.casefold())

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, term: object) -> bool:
        return isinstance(term, str) and _norm(term) in self._entries

    def get(self, term: str) -> PronunciationEntry | None:
        return self._entries.get(_norm(term))

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "entries": {
                e.term: e.say
                if e.case_sensitive == any(c.isupper() for c in e.term)
                else {"say": e.say, "case_sensitive": e.case_sensitive}
                for e in self.entries
            },
        }

    # -- replacement ---------------------------------------------------------

    def _pattern(self) -> re.Pattern[str] | None:
        if self._regex is None and self._entries:
            ordered = sorted(self._entries.values(), key=lambda e: len(e.term), reverse=True)
            alternatives = "|".join(e.pattern() for e in ordered)
            self._regex = re.compile(f"{_BEFORE}(?:{alternatives}){_AFTER}")
        return self._regex

    def apply(self, text: str) -> str:
        """Return ``text`` with every dictionary term replaced by its spoken form."""
        regex = self._pattern()
        if regex is None or not text:
            return text
        spans = [(m.start(), m.end()) for m in _PROTECTED.finditer(text)]
        starts = [s for s, _ in spans]

        def protected(pos: int) -> bool:
            i = bisect.bisect_right(starts, pos) - 1
            return i >= 0 and pos < spans[i][1]

        def replace(m: re.Match[str]) -> str:
            if protected(m.start()):
                return m.group(0)
            entry = self._entries.get(_norm(m.group(0)))
            return entry.say if entry is not None else m.group(0)

        return regex.sub(replace, text)
