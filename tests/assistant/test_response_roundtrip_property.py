"""Property 71: Assistant_Response round trip and robust parsing (task 14.3).

Round trip: every valid :class:`AssistantResponse` printed with
:func:`print_response` parses back to an equal value (same message, actions in
order, sources in order, account facts in order, same ``unknown`` flag), also
from UTF-8 bytes, and printing the re-parsed value gives the same canonical text.

Robust parsing: for arbitrary text (including lone surrogates), arbitrary bytes,
mutated valid replies, deeply nested JSON, JSON with wrong types or unknown keys,
over-long text and non-text values, :func:`parse` either returns a complete,
valid response or raises :class:`ResponseParseError`, never another exception.
A returned value is never partial: it is an ``AssistantResponse`` that itself
round-trips.
"""

from __future__ import annotations

import json

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.assistant.response import (
    ACCOUNT_FACT_MAX,
    ACCOUNT_FACTS_MAX,
    ACTION_ID_MAX,
    KB_ID_MAX,
    LABEL_MAX,
    MAX_ACTIONS_LIMIT,
    MESSAGE_MAX,
    RESPONSE_KEYS,
    SOURCES_MAX,
    TEXT_MAX_CHARS,
    AssistantAction,
    AssistantResponse,
    ResponseParseError,
    SourceRef,
    parse,
    print_response,
)

# --- strategies: valid responses ----------------------------------------------------------


def _field(max_len: int, *, size: int = 40) -> st.SearchStrategy[str]:
    """Non-blank text of at most ``max_len`` characters (any Unicode except surrogates)."""
    return st.text(min_size=1, max_size=min(max_len, size)).filter(str.strip)


messages = st.one_of(
    _field(MESSAGE_MAX, size=300),
    st.builds(lambda s, n: (s * n)[:MESSAGE_MAX], _field(20), st.integers(1, MESSAGE_MAX)),  # up to the limit
)
actions = st.builds(AssistantAction, id=_field(ACTION_ID_MAX), label=_field(LABEL_MAX))
sources = st.builds(SourceRef, kb_id=_field(KB_ID_MAX, size=60))


@st.composite
def responses(draw: st.DrawFn) -> AssistantResponse:
    return AssistantResponse(
        message=draw(messages),
        actions=tuple(draw(st.lists(actions, max_size=MAX_ACTIONS_LIMIT))),
        sources=tuple(draw(st.lists(sources, max_size=SOURCES_MAX))),
        account_facts=tuple(draw(st.lists(_field(ACCOUNT_FACT_MAX), max_size=ACCOUNT_FACTS_MAX))),
        unknown=draw(st.booleans()),
    )


# --- strategies: hostile input -------------------------------------------------------------

_any_char = st.one_of(st.characters(), st.integers(0xD800, 0xDFFF).map(chr))  # with lone surrogates
arbitrary_text = st.lists(_any_char, max_size=200).map("".join)

json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False, allow_infinity=False) | st.text(max_size=20),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=8), inner, max_size=4),
    max_leaves=12,
)


@st.composite
def wrong_types(draw: st.DrawFn) -> str:
    """A reply-shaped JSON object whose values (and sometimes keys) are of arbitrary types."""
    item = st.one_of(
        json_values,
        st.fixed_dictionaries({"id": json_values, "label": json_values}),
        st.fixed_dictionaries({"kb_id": json_values}),
    )
    candidates = {
        "message": st.one_of(json_values, _field(MESSAGE_MAX)),
        "actions": st.one_of(json_values, st.lists(item, max_size=12)),
        "sources": st.one_of(json_values, st.lists(item, max_size=4)),
        "account_facts": st.one_of(json_values, st.lists(json_values, max_size=12)),
        "unknown": json_values,
    }
    keys = draw(st.lists(st.sampled_from(RESPONSE_KEYS), unique=True))
    doc = {key: draw(candidates[key]) for key in keys}
    doc.update(draw(st.dictionaries(st.text(max_size=8), json_values, max_size=2)))
    return json.dumps(doc, ensure_ascii=draw(st.booleans()))


@st.composite
def mutated(draw: st.DrawFn) -> str:
    """A valid canonical reply after a few random character-level edits."""
    text = print_response(draw(responses()))
    for _ in range(draw(st.integers(1, 4))):
        op = draw(st.sampled_from(("delete", "insert", "replace", "truncate", "duplicate")))
        i = draw(st.integers(0, len(text)))
        j = draw(st.integers(i, min(len(text), i + 8)))
        if op == "delete":
            text = text[:i] + text[j:]
        elif op == "insert":
            text = text[:i] + draw(st.sampled_from(list('{}[]",:\\ 0tfn') + ["\ud800", "\x00"])) + text[i:]
        elif op == "replace":
            text = text[:i] + draw(arbitrary_text.filter(bool)) + text[j:]
        elif op == "truncate":
            text = text[:i]
        else:
            text = text[:j] + text[i:j] + text[j:]
    return text


@st.composite
def deeply_nested(draw: st.DrawFn) -> str:
    depth = draw(st.integers(1, TEXT_MAX_CHARS // 2))
    opener, closer = draw(st.sampled_from((("[", "]"), ('{"a":', "}"), ('{"message":', "}"))))
    body = opener * depth + draw(st.sampled_from(('"x"', "1", "", "[]"))) + closer * draw(st.integers(0, depth))
    if draw(st.booleans()):
        body = '{"message":"hi","actions":' + body + "}"
    return body


over_long = st.builds(
    lambda r, pad: print_response(r)[:-1] + " " * pad + "}",
    responses(),
    st.integers(TEXT_MAX_CHARS, TEXT_MAX_CHARS + 10),
)
non_text = st.sampled_from([None, 0, 1.5, True, [], {}, ("x",), {"message": "hi"}, object()])

hostile = st.one_of(
    arbitrary_text,
    st.binary(max_size=200),
    arbitrary_text.map(lambda s: s.encode("utf-8", "surrogatepass")),
    mutated(),
    mutated().map(lambda s: s.encode("utf-8", "surrogatepass")),
    deeply_nested(),
    wrong_types(),
    over_long,
    non_text,
)


# --- properties ----------------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 71: Assistant_Response round trip and robust parsing
@settings(max_examples=200, deadline=None)
@given(data=st.data(), resp=responses())
def test_assistant_response_round_trip(data, resp):
    """Property 71 (round trip): parse(print(r)) == r for every valid r.

    **Validates: Requirements 25.9, 25.10**
    """
    max_actions = data.draw(st.integers(max(1, len(resp.actions)), MAX_ACTIONS_LIMIT), label="max_actions")
    printed = print_response(resp)

    parsed = parse(printed, max_actions=max_actions)
    assert parsed == resp
    assert parsed.action_ids == resp.action_ids and parsed.kb_ids == resp.kb_ids
    assert parsed.account_facts == resp.account_facts and parsed.unknown is resp.unknown
    assert parse(print_response(parsed), max_actions=max_actions) == resp
    assert print_response(parsed) == printed  # canonical text is stable
    assert parse(printed.encode("utf-8"), max_actions=max_actions) == resp


# Feature: paid-access-security-and-assistant, Property 71: Assistant_Response round trip and robust parsing
@settings(max_examples=200, deadline=None)
@given(text=hostile, max_actions=st.integers(1, MAX_ACTIONS_LIMIT))
def test_parse_returns_valid_response_or_parse_error(text, max_actions):
    """Property 71 (robust parsing): parse never raises anything but ResponseParseError.

    **Validates: Requirements 25.9, 25.10**
    """
    try:
        result = parse(text, max_actions=max_actions)
    except ResponseParseError as exc:
        assert isinstance(exc.reason, str) and exc.reason
        return
    # No partial content: a returned value is a complete, valid response.
    assert isinstance(result, AssistantResponse)
    assert len(result.actions) <= max_actions
    assert parse(print_response(result), max_actions=max_actions) == result
