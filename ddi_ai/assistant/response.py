"""Assistant_Response model, parser and canonical printer (task 14.2; Req 25.9, 25.10).

The LLM is asked to reply with one JSON object::

    {"message": "string (1..4000)",
     "actions": [{"id": "open_pricing", "label": "See plans"}],
     "sources": [{"kb_id": "plan:pro-monthly"}],
     "account_facts": ["credit_balance"],
     "unknown": false}

:func:`parse` turns that text into an :class:`AssistantResponse` or raises
:class:`ResponseParseError`, and nothing else, whatever the input (non-JSON,
deeply nested JSON, wrong types, unknown or duplicate keys, too many actions,
an empty message). A failed parse yields no partial content: the caller
discards the whole reply and shows the fallback (Req 25.10).

``message`` is required. ``actions``, ``sources``, ``account_facts`` and
``unknown`` default to empty / ``false`` when absent. Action ids and KB ids are
only checked for shape here. Allowlist, permission and Knowledge_Base
existence checks belong to ``guard.py``, which removes bad items instead of
discarding the reply (Req 25.11).

:func:`print_response` (also exported as ``print``, per the design) emits
canonical JSON: keys in the order above, compact separators,
``ensure_ascii=False``. ``parse(print_response(r)) == r`` for every valid
``r`` (Req 25.9): same message, same actions in the same order, same sources
in the same order, same account facts in the same order and same ``unknown``
flag.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

__all__ = [
    "ACCOUNT_FACTS_MAX",
    "ACCOUNT_FACT_MAX",
    "ACTION_ID_MAX",
    "DEFAULT_MAX_ACTIONS",
    "KB_ID_MAX",
    "LABEL_MAX",
    "MAX_ACTIONS_LIMIT",
    "MESSAGE_MAX",
    "RESPONSE_KEYS",
    "SOURCES_MAX",
    "TEXT_MAX_CHARS",
    "AssistantAction",
    "AssistantResponse",
    "ResponseParseError",
    "SourceRef",
    "parse",
    "print_response",
]

MESSAGE_MAX = 4000
DEFAULT_MAX_ACTIONS = 3  # assistant.max_actions default (Req 25.4)
MAX_ACTIONS_LIMIT = 10  # upper bound of assistant.max_actions
ACTION_ID_MAX = 64
LABEL_MAX = 80
KB_ID_MAX = 200
SOURCES_MAX = 20
ACCOUNT_FACTS_MAX = 10
ACCOUNT_FACT_MAX = 64
# Longest reply text parse() will read. A valid response is far shorter, even
# with every character \u-escaped; this bounds the work done on hostile input.
TEXT_MAX_CHARS = 100_000

RESPONSE_KEYS: tuple[str, ...] = ("message", "actions", "sources", "account_facts", "unknown")
_ACTION_KEYS: tuple[str, ...] = ("id", "label")
_SOURCE_KEYS: tuple[str, ...] = ("kb_id",)


class ResponseParseError(ValueError):
    """The LLM reply is not a valid Assistant_Response. ``reason`` names the failing part."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"invalid Assistant_Response: {reason}")


# ============================================================ validation


def _check_text(value: Any, where: str, max_len: int) -> None:
    """Raise ValueError unless ``value`` is non-blank UTF-8-encodable text of at most ``max_len`` chars."""
    if not isinstance(value, str):
        raise ValueError(f"{where} must be a string, got {type(value).__name__}")
    if not value.strip():
        raise ValueError(f"{where} is empty")
    if len(value) > max_len:
        raise ValueError(f"{where} is longer than {max_len} characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{where} contains characters that are not valid Unicode") from None


def _as_tuple(value: Any, where: str, kind: type, max_items: int) -> tuple[Any, ...]:
    if isinstance(value, (str, bytes, bytearray, Mapping)) or not isinstance(value, Iterable):
        raise ValueError(f"{where} must be a list, got {type(value).__name__}")
    items = tuple(value)
    if len(items) > max_items:
        raise ValueError(f"{where} has {len(items)} items, at most {max_items} allowed")
    for i, item in enumerate(items):
        if not isinstance(item, kind):
            raise ValueError(f"{where}[{i}] must be a {kind.__name__}, got {type(item).__name__}")
    return items


# ================================================================= model


@dataclass(frozen=True, slots=True)
class AssistantAction:
    """A navigation action offered with a reply: allowlist action id plus button label."""

    id: str
    label: str

    def __post_init__(self) -> None:
        _check_text(self.id, "action id", ACTION_ID_MAX)
        _check_text(self.label, "action label", LABEL_MAX)


@dataclass(frozen=True, slots=True)
class SourceRef:
    """A Knowledge_Base source reference (``getting-started``, ``plan:<id>``, ``legal:<type>``)."""

    kb_id: str

    def __post_init__(self) -> None:
        _check_text(self.kb_id, "source kb_id", KB_ID_MAX)


@dataclass(frozen=True, slots=True)
class AssistantResponse:
    """A structured Assistant reply. Sequences are stored as tuples; order is significant."""

    message: str
    actions: tuple[AssistantAction, ...] = ()
    sources: tuple[SourceRef, ...] = ()
    account_facts: tuple[str, ...] = ()
    unknown: bool = False

    def __post_init__(self) -> None:
        _check_text(self.message, "message", MESSAGE_MAX)
        object.__setattr__(
            self, "actions", _as_tuple(self.actions, "actions", AssistantAction, MAX_ACTIONS_LIMIT)
        )
        object.__setattr__(self, "sources", _as_tuple(self.sources, "sources", SourceRef, SOURCES_MAX))
        facts = _as_tuple(self.account_facts, "account_facts", str, ACCOUNT_FACTS_MAX)
        for i, fact in enumerate(facts):
            _check_text(fact, f"account_facts[{i}]", ACCOUNT_FACT_MAX)
        object.__setattr__(self, "account_facts", facts)
        if type(self.unknown) is not bool:
            raise ValueError(f"unknown must be a boolean, got {type(self.unknown).__name__}")

    @property
    def action_ids(self) -> tuple[str, ...]:
        return tuple(a.id for a in self.actions)

    @property
    def kb_ids(self) -> tuple[str, ...]:
        return tuple(s.kb_id for s in self.sources)

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready dict with keys in canonical order (the SSE ``done`` payload)."""
        return {
            "message": self.message,
            "actions": [{"id": a.id, "label": a.label} for a in self.actions],
            "sources": [{"kb_id": s.kb_id} for s in self.sources],
            "account_facts": list(self.account_facts),
            "unknown": self.unknown,
        }


# ================================================================ parser


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key in JSON object")
        out[key] = value
    return out


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not allowed")


def _check_keys(obj: Mapping[str, Any], allowed: tuple[str, ...], required: tuple[str, ...], where: str) -> None:
    unknown = [k for k in obj if k not in allowed]
    if unknown:
        names = ", ".join(repr(k[:32]) for k in sorted(unknown)[:5])
        more = f" and {len(unknown) - 5} more" if len(unknown) > 5 else ""
        raise ValueError(f"unknown key(s) in {where}: {names}{more} (allowed: {', '.join(allowed)})")
    missing = [k for k in required if k not in obj]
    if missing:
        raise ValueError(f"{where} is missing required key(s): {', '.join(missing)}")


def _list(data: Mapping[str, Any], key: str) -> list[Any]:
    value = data.get(key, [])
    if not isinstance(value, list):
        raise ValueError(f"{key} must be a list, got {type(value).__name__}")
    return value


def _object(item: Any, where: str, keys: tuple[str, ...]) -> Mapping[str, Any]:
    if not isinstance(item, dict):
        raise ValueError(f"{where} must be an object, got {type(item).__name__}")
    _check_keys(item, keys, keys, where)
    return item


def _parse(text: Any, max_actions: int) -> AssistantResponse:
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8")
    if not isinstance(text, str):
        raise ValueError(f"reply must be text, got {type(text).__name__}")
    if len(text) > TEXT_MAX_CHARS:
        raise ValueError(f"reply is longer than {TEXT_MAX_CHARS} characters")

    data = json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)
    if not isinstance(data, dict):
        raise ValueError(f"reply must be a JSON object, got {type(data).__name__}")
    _check_keys(data, RESPONSE_KEYS, ("message",), "reply")

    raw_actions = _list(data, "actions")
    if len(raw_actions) > max_actions:
        raise ValueError(f"actions has {len(raw_actions)} items, at most {max_actions} allowed")
    actions = []
    for i, item in enumerate(raw_actions):
        obj = _object(item, f"actions[{i}]", _ACTION_KEYS)
        _check_text(obj["id"], f"actions[{i}].id", ACTION_ID_MAX)
        _check_text(obj["label"], f"actions[{i}].label", LABEL_MAX)
        actions.append(AssistantAction(id=obj["id"], label=obj["label"]))

    raw_sources = _list(data, "sources")
    sources = []
    for i, item in enumerate(raw_sources):
        obj = _object(item, f"sources[{i}]", _SOURCE_KEYS)
        _check_text(obj["kb_id"], f"sources[{i}].kb_id", KB_ID_MAX)
        sources.append(SourceRef(kb_id=obj["kb_id"]))

    return AssistantResponse(
        message=data["message"],
        actions=tuple(actions),
        sources=tuple(sources),
        account_facts=tuple(_list(data, "account_facts")),
        unknown=data.get("unknown", False),
    )


def parse(text: str | bytes, *, max_actions: int = DEFAULT_MAX_ACTIONS) -> AssistantResponse:
    """Parse an LLM reply into an :class:`AssistantResponse`.

    Raises :class:`ResponseParseError` for any input that is not a valid
    Assistant_Response, and no other exception. ``max_actions`` is the
    configured ``assistant.max_actions`` (1..10); an out-of-range value is a
    caller bug and raises a plain ``ValueError`` before the text is read.
    """
    if type(max_actions) is not int or not 1 <= max_actions <= MAX_ACTIONS_LIMIT:
        raise ValueError(f"max_actions must be an integer from 1 to {MAX_ACTIONS_LIMIT}")
    try:
        return _parse(text, max_actions)
    except ResponseParseError:
        raise
    except json.JSONDecodeError as exc:
        raise ResponseParseError(f"not valid JSON: {exc.msg} at line {exc.lineno} column {exc.colno}") from None
    except UnicodeDecodeError:
        raise ResponseParseError("reply is not valid UTF-8") from None
    except RecursionError:
        raise ResponseParseError("JSON is nested too deeply") from None
    except ValueError as exc:
        raise ResponseParseError(str(exc)) from None
    except Exception as exc:  # noqa: BLE001 - parse must never raise anything else (Req 25.10)
        raise ResponseParseError(f"reply could not be read ({type(exc).__name__})") from None


# =============================================================== printer


def print_response(resp: AssistantResponse) -> str:
    """Canonical JSON for ``resp``: fixed key order, compact separators, ``ensure_ascii=False``."""
    if not isinstance(resp, AssistantResponse):
        raise TypeError(f"expected AssistantResponse, got {type(resp).__name__}")
    return json.dumps(resp.to_dict(), ensure_ascii=False, separators=(",", ":"))


# The design names the printer ``print(resp)``. Use it as ``response.print(...)``;
# it is left out of ``__all__`` so ``import *`` never shadows the builtin.
print = print_response  # noqa: A001
