"""Unit tests for the Assistant_Response parser and printer (task 14.2; Req 25.9, 25.10)."""

from __future__ import annotations

import json

import pytest

from ddi_ai.assistant import response as resp_mod
from ddi_ai.assistant.response import (
    MESSAGE_MAX,
    TEXT_MAX_CHARS,
    AssistantAction,
    AssistantResponse,
    ResponseParseError,
    SourceRef,
    parse,
    print_response,
)

FULL = AssistantResponse(
    message="The Pro plan costs 19.00 EUR a month.\nIt includes 100 Credits.",
    actions=(AssistantAction("open_pricing", "See plans"), AssistantAction("contact_support", "Contact support")),
    sources=(SourceRef("plan:pro-monthly"), SourceRef("getting-started")),
    account_facts=("credit_balance",),
    unknown=False,
)


def _reply(**overrides: object) -> str:
    data: dict[str, object] = {"message": "Hello", "actions": [], "sources": [], "account_facts": [], "unknown": False}
    data.update(overrides)
    return json.dumps(data)


# ------------------------------------------------------------ round trip


def test_print_is_canonical_compact_json_in_key_order() -> None:
    text = print_response(FULL)
    assert text == (
        '{"message":"The Pro plan costs 19.00 EUR a month.\\nIt includes 100 Credits.",'
        '"actions":[{"id":"open_pricing","label":"See plans"},{"id":"contact_support","label":"Contact support"}],'
        '"sources":[{"kb_id":"plan:pro-monthly"},{"kb_id":"getting-started"}],'
        '"account_facts":["credit_balance"],"unknown":false}'
    )


def test_parse_print_round_trip_preserves_order() -> None:
    parsed = parse(print_response(FULL))
    assert parsed == FULL
    assert parsed.action_ids == ("open_pricing", "contact_support")
    assert parsed.kb_ids == ("plan:pro-monthly", "getting-started")
    assert print_response(parsed) == print_response(FULL)


def test_non_ascii_and_escapes_survive_round_trip() -> None:
    r = AssistantResponse(message='Grüße "quoted" \\ back\tslash — 日本語 😀', unknown=True)
    text = print_response(r)
    assert "Grüße" in text and "日本語" in text  # ensure_ascii=False
    assert parse(text) == r


def test_optional_keys_default_and_key_order_does_not_matter() -> None:
    assert parse('{"message":"Hi"}') == AssistantResponse(message="Hi")
    reordered = '{"unknown":true,"sources":[{"kb_id":"legal:privacy"}],"message":"I don\'t know."}'
    assert parse(reordered) == AssistantResponse(message="I don't know.", sources=(SourceRef("legal:privacy"),), unknown=True)


def test_surrounding_whitespace_and_bytes_input_accepted() -> None:
    assert parse("  \n" + _reply() + "\n ") == AssistantResponse(message="Hello")
    assert parse(_reply(message="Héllo").encode("utf-8")) == AssistantResponse(message="Héllo")


def test_print_alias_matches_design_name() -> None:
    assert resp_mod.print is print_response
    assert "print" not in resp_mod.__all__


def test_action_and_kb_ids_are_shape_checked_only() -> None:
    # Allowlist / KB existence filtering is guard.py's job (Req 25.11), not the parser's.
    r = parse(_reply(actions=[{"id": "delete_account", "label": "Delete"}], sources=[{"kb_id": "no-such-entry"}]))
    assert r.action_ids == ("delete_account",) and r.kb_ids == ("no-such-entry",)


# --------------------------------------------------------------- rejects


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (_reply(extra=1), "unknown key(s) in reply"),
        (_reply(actions=[{"id": "open_pricing", "label": "x", "route": "/x"}]), "unknown key(s) in actions[0]"),
        (_reply(sources=[{"kb_id": "a", "score": 1}]), "unknown key(s) in sources[0]"),
        (_reply(actions=[{"id": "open_pricing"}]), "actions[0] is missing required key(s): label"),
        (json.dumps({"actions": []}), "missing required key(s): message"),
        (_reply(message=1), "message must be a string"),
        (_reply(message=None), "message must be a string"),
        (_reply(unknown=1), "unknown must be a boolean"),
        (_reply(unknown="false"), "unknown must be a boolean"),
        (_reply(actions={"id": "open_pricing"}), "actions must be a list"),
        (_reply(actions=["open_pricing"]), "actions[0] must be an object"),
        (_reply(actions=[{"id": 3, "label": "x"}]), "actions[0].id must be a string"),
        (_reply(actions=[{"id": "open_pricing", "label": " "}]), "actions[0].label is empty"),
        (_reply(sources="plan:pro"), "sources must be a list"),
        (_reply(sources=[{"kb_id": ""}]), "sources[0].kb_id is empty"),
        (_reply(account_facts=[1]), "account_facts[0] must be a str"),
        (_reply(account_facts="credit_balance"), "account_facts must be a list"),
        (_reply(message=""), "message is empty"),
        (_reply(message="  \n\t "), "message is empty"),
        (_reply(message="x" * (MESSAGE_MAX + 1)), f"longer than {MESSAGE_MAX}"),
        ('{"message":"a","message":"b"}', "duplicate key"),
        ('{"message":"a","unknown":NaN}', "NaN is not allowed"),
        ('["message"]', "reply must be a JSON object"),
        ('"just a string"', "reply must be a JSON object"),
        ("Sure! Here is my answer.", "not valid JSON"),
        ("", "not valid JSON"),
        ('{"message":"a"', "not valid JSON"),
        ('{"message":"a"} trailing', "not valid JSON"),
        ('{"message":"\\ud800"}', "not valid Unicode"),
    ],
)
def test_parse_rejects_invalid_replies(text: str, reason: str) -> None:
    with pytest.raises(ResponseParseError) as info:
        parse(text)
    assert reason in info.value.reason


def test_too_many_actions_rejected_against_max_actions() -> None:
    actions = [{"id": f"a{i}", "label": f"Action {i}"} for i in range(4)]
    with pytest.raises(ResponseParseError, match="at most 3 allowed"):
        parse(_reply(actions=actions))
    assert len(parse(_reply(actions=actions), max_actions=4).actions) == 4
    assert len(parse(_reply(actions=actions[:3])).actions) == 3


@pytest.mark.parametrize("bad", [0, 11, True, 2.0])
def test_invalid_max_actions_argument_is_a_caller_error(bad: object) -> None:
    with pytest.raises(ValueError, match="max_actions"):
        parse(_reply(), max_actions=bad)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "text",
    [
        "[" * 50_000 + "]" * 50_000,
        '{"message":"x","actions":' + "[" * 30_000 + "]" * 30_000 + "}",
        '{"message":"x","sources":[' + '{"a":' * 10_000 + "1" + "}" * 10_000 + "]}",
    ],
    # Short ids: the default id embeds the whole string, and pytest copies the test
    # id into PYTEST_CURRENT_TEST, which Windows caps at 32,767 characters.
    ids=["nested-arrays", "nested-actions", "nested-source-objects"],
)
def test_deeply_nested_json_raises_only_parse_error(text: str) -> None:
    with pytest.raises(ResponseParseError):
        parse(text)


@pytest.mark.parametrize(
    "value",
    [None, 42, ["{}"], {"message": "hi"}, b"\xff\xfe", "\ufeff" + '{"message":"x"}', "x" * (TEXT_MAX_CHARS + 1)],
    ids=["none", "int", "list", "dict", "bytes", "bom-prefixed", "oversized"],
)
def test_non_text_and_oversized_input_raise_only_parse_error(value: object) -> None:
    with pytest.raises(ResponseParseError):
        parse(value)  # type: ignore[arg-type]


def test_huge_integer_raises_only_parse_error() -> None:
    with pytest.raises(ResponseParseError):
        parse('{"message":"x","unknown":' + "9" * 5000 + "}")


def test_parse_error_is_value_error_and_hides_input() -> None:
    secret = "sk_live_should_not_leak"
    with pytest.raises(ResponseParseError) as info:
        parse(f"not json {secret}")
    assert isinstance(info.value, ValueError)
    assert secret not in str(info.value)


# ----------------------------------------------------------------- model


def test_model_validates_on_construction_and_stores_tuples() -> None:
    r = AssistantResponse(message="Hi", actions=[AssistantAction("open_catalogue", "Catalogue")], account_facts=["role"])  # type: ignore[arg-type]
    assert isinstance(r.actions, tuple) and isinstance(r.account_facts, tuple)
    with pytest.raises(ValueError, match="message is empty"):
        AssistantResponse(message=" ")
    with pytest.raises(ValueError, match="unknown must be a boolean"):
        AssistantResponse(message="Hi", unknown=0)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="actions\\[0\\] must be a AssistantAction"):
        AssistantResponse(message="Hi", actions=({"id": "x", "label": "y"},))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="action label is empty"):
        AssistantAction("open_pricing", "")


def test_print_rejects_non_response() -> None:
    with pytest.raises(TypeError):
        print_response({"message": "hi"})  # type: ignore[arg-type]
