"""scripts/check_openapi_bounds.py on synthetic OpenAPI schemas (paid-access task 25.4; Req 19.4).

The real app is not asserted to pass here: the checker runs in CI on its own.
"""

from __future__ import annotations

import json
from typing import Any

from tests.scripts._load import load_script

bounds = load_script("check_openapi_bounds")

JSON = "application/json"
BODY = f"body[{JSON}]"
BODY_PTR = "#/paths/~1items/post/requestBody/content/application~1json/schema"


def body_spec(schema: Any, components: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "paths": {"/items": {"post": {"requestBody": {"content": {JSON: {"schema": schema}}}}}},
        "components": {"schemas": components or {}},
    }


def lines(spec: dict[str, Any]) -> list[str]:
    return [str(o) for o in bounds.find_offenders(spec)]


def test_bounded_schemas_pass() -> None:
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "maxLength": 200},
            "count": {"type": "integer", "minimum": 0, "maximum": 10},
            "ratio": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1},
            "tags": {"type": "array", "maxItems": 5, "items": {"type": "string", "maxLength": 40}},
            "flag": {"type": "boolean"},
            "note": {"anyOf": [{"type": "string", "maxLength": 10}, {"type": "null"}]},
        },
    }
    assert lines(body_spec(schema)) == []


def test_string_without_max_length_is_reported_with_pointer() -> None:
    schema = {"type": "object", "properties": {"name": {"type": "string", "minLength": 1}}}
    assert lines(body_spec(schema)) == [f"POST /items {BODY}: {BODY_PTR}/properties/name string without maxLength"]


def test_enum_const_and_binary_strings_are_exempt() -> None:
    schema = {
        "type": "object",
        "properties": {
            "level": {"type": "string", "enum": ["a", "b"]},
            "confirm": {"type": "boolean", "const": True},
            "kind": {"type": "string", "const": "x"},
            "file": {"type": "string", "format": "binary"},
        },
    }
    assert lines(body_spec(schema)) == []


def test_numbers_need_both_bounds() -> None:
    schema = {
        "type": "object",
        "properties": {
            "a": {"type": "integer"},
            "b": {"type": "integer", "minimum": 1},
            "c": {"type": "number", "exclusiveMinimum": 0},
            "d": {"type": "number", "exclusiveMinimum": True, "exclusiveMaximum": True},  # 3.0 flags are no bounds
            "e": {"type": ["integer", "null"], "minimum": 0, "maximum": 9},
        },
    }
    assert lines(body_spec(schema)) == [
        f"POST /items {BODY}: {BODY_PTR}/properties/a integer without minimum and maximum",
        f"POST /items {BODY}: {BODY_PTR}/properties/b integer without maximum",
        f"POST /items {BODY}: {BODY_PTR}/properties/c number without maximum",
        f"POST /items {BODY}: {BODY_PTR}/properties/d number without minimum and maximum",
    ]


def test_array_without_max_items_and_its_items_are_checked() -> None:
    schema = {"type": "array", "items": {"type": "string"}}
    assert lines(body_spec(schema)) == [
        f"POST /items {BODY}: {BODY_PTR} array without maxItems",
        f"POST /items {BODY}: {BODY_PTR}/items string without maxLength",
    ]


def test_refs_combinators_and_additional_properties_are_followed() -> None:
    components = {
        "Outer": {
            "allOf": [{"$ref": "#/components/schemas/Inner"}],
            "properties": {
                "meta": {"type": "object", "additionalProperties": {"type": "integer", "maximum": 5}},
                "pick": {"oneOf": [{"type": "array", "maxItems": 2, "items": {"type": "number"}}]},
            },
        },
        "Inner": {"type": "object", "properties": {"id": {"type": "string"}}},
    }
    assert lines(body_spec({"$ref": "#/components/schemas/Outer"}, components)) == [
        f"POST /items {BODY}: #/components/schemas/Inner/properties/id string without maxLength",
        f"POST /items {BODY}: #/components/schemas/Outer/properties/meta/additionalProperties integer without minimum",
        f"POST /items {BODY}: #/components/schemas/Outer/properties/pick/oneOf/0/items number without minimum and maximum",
    ]


def test_recursive_ref_terminates() -> None:
    components = {
        "Node": {
            "type": "object",
            "properties": {
                "label": {"type": "string"},
                "children": {"type": "array", "maxItems": 3, "items": {"$ref": "#/components/schemas/Node"}},
            },
        }
    }
    assert lines(body_spec({"$ref": "#/components/schemas/Node"}, components)) == [
        f"POST /items {BODY}: #/components/schemas/Node/properties/label string without maxLength",
    ]


def test_parameters_are_checked_and_responses_ignored() -> None:
    spec = {
        "openapi": "3.1.0",
        "paths": {
            "/items/{slug}": {
                "parameters": [{"name": "slug", "in": "path", "schema": {"type": "string"}}],
                "get": {
                    "parameters": [
                        {"name": "limit", "in": "query", "schema": {"type": "integer", "minimum": 1, "maximum": 50}},
                        {"$ref": "#/components/parameters/Sort"},
                    ],
                    "responses": {"200": {"content": {JSON: {"schema": {"type": "string"}}}}},
                },
            }
        },
        "components": {"parameters": {"Sort": {"name": "sort", "in": "query", "schema": {"type": "string"}}}},
    }
    assert lines(spec) == [
        "GET /items/{slug} path[slug]: #/paths/~1items~1{slug}/parameters/0/schema string without maxLength",
        "GET /items/{slug} query[sort]: #/components/parameters/Sort/schema string without maxLength",
    ]


def test_main_exit_status_and_output(tmp_path, capsys) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(body_spec({"type": "string"})), encoding="utf-8")
    assert bounds.main(["--schema", str(bad)]) == 1
    assert capsys.readouterr().out.splitlines() == [f"POST /items {BODY}: {BODY_PTR} string without maxLength"]

    good = tmp_path / "good.json"
    good.write_text(json.dumps(body_spec({"type": "string", "maxLength": 3})), encoding="utf-8")
    assert bounds.main(["--schema", str(good)]) == 0

    assert bounds.main(["--schema", str(tmp_path / "missing.json")]) == 2
