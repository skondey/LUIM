"""Fail when an API input schema is unbounded (paid-access task 25.4; Req 19.4).

Builds the app's OpenAPI schema offline (``test`` profile config, no database,
no readiness checks) or reads a saved schema with ``--schema``, then walks the
schema of every request body and every path, query, header and cookie
parameter. ``$ref`` (local ``#/...`` refs), ``allOf``/``anyOf``/``oneOf``,
``items``/``prefixItems``, ``properties``/``patternProperties`` and
``additionalProperties`` are followed. Response schemas are not checked.

Rules (a schema with ``enum`` or ``const`` is exempt from all of them):

* ``string``: needs ``maxLength`` (binary uploads, ``format: binary``, are exempt);
* ``integer`` / ``number``: needs ``minimum`` (or a numeric ``exclusiveMinimum``)
  and ``maximum`` (or a numeric ``exclusiveMaximum``);
* ``array``: needs ``maxItems``.

Each offender is printed as ``<METHOD> <path> <location>: <json-pointer> <problem>``,
where ``location`` is ``query[name]``, ``path[name]``, ``header[name]``,
``cookie[name]`` or ``body[media/type]`` and the pointer is where the
unbounded schema is defined (a ``#/components/...`` pointer when reached through
a ``$ref``). Exit status: 0 clean, 1 offenders found, 2 the schema could not be
built or read.

Usage::

    python scripts/check_openapi_bounds.py               # the app, test profile
    python scripts/check_openapi_bounds.py --profile dev
    python scripts/check_openapi_bounds.py --schema openapi.json
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

REPO_ROOT = Path(__file__).resolve().parents[1]
HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
COMBINATORS = ("allOf", "anyOf", "oneOf", "prefixItems")
PROPERTY_MAPS = ("properties", "patternProperties")
BINARY_MEDIA = "application/octet-stream"


class Offender(NamedTuple):
    method: str
    path: str
    location: str
    pointer: str
    problem: str

    def __str__(self) -> str:
        return f"{self.method} {self.path} {self.location}: {self.pointer} {self.problem}"


# ------------------------------------------------------------------ JSON pointers


def escape_token(token: str) -> str:
    """One JSON-pointer reference token (RFC 6901)."""
    return token.replace("~", "~0").replace("/", "~1")


def resolve_ref(spec: Mapping[str, Any], ref: str) -> Any:
    """The node a local ``#/...`` ref points to, or None."""
    if ref != "#" and not ref.startswith("#/"):
        return None  # remote or anchor refs are not followed
    node: Any = spec
    for raw in ref[1:].split("/")[1:]:  # "#/a/b" -> ["a", "b"]; "#" -> []
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, Mapping) and token in node:
            node = node[token]
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            return None
    return node


def _deref(spec: Mapping[str, Any], node: Any, pointer: str) -> tuple[Any, str]:
    """Follow ``$ref`` chains on a parameter / request-body object (not a schema)."""
    seen: set[str] = set()
    while isinstance(node, Mapping) and isinstance(node.get("$ref"), str) and node["$ref"] not in seen:
        seen.add(node["$ref"])
        pointer = node["$ref"]
        node = resolve_ref(spec, pointer)
    return node, pointer


# ------------------------------------------------------------------ rules


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _types(schema: Mapping[str, Any]) -> set[str]:
    declared = schema.get("type")
    if isinstance(declared, str):
        return {declared}
    if isinstance(declared, list):
        return {t for t in declared if isinstance(t, str)}
    return set()


def _is_binary(schema: Mapping[str, Any]) -> bool:
    return schema.get("format") == "binary" or schema.get("contentMediaType") == BINARY_MEDIA


def schema_problems(schema: Mapping[str, Any]) -> list[str]:
    """Bound problems of one schema node (its sub-schemas are not looked at)."""
    if "enum" in schema or "const" in schema:
        return []
    types = _types(schema)
    problems: list[str] = []
    if "string" in types and "maxLength" not in schema and not _is_binary(schema):
        problems.append("string without maxLength")
    numeric = "number" if "number" in types else "integer" if "integer" in types else None
    if numeric is not None:
        lower = "minimum" in schema or _is_number(schema.get("exclusiveMinimum"))
        upper = "maximum" in schema or _is_number(schema.get("exclusiveMaximum"))
        missing = [name for name, ok in (("minimum", lower), ("maximum", upper)) if not ok]
        if missing:
            problems.append(f"{numeric} without {' and '.join(missing)}")
    if "array" in types and "maxItems" not in schema:
        problems.append("array without maxItems")
    return problems


def walk_schema(
    spec: Mapping[str, Any],
    schema: Any,
    pointer: str,
    report: Callable[[str, str], None],
    stack: frozenset[str] = frozenset(),
) -> None:
    """Check ``schema`` and everything it contains; ``report(pointer, problem)`` per offence."""
    if not isinstance(schema, Mapping):
        return  # boolean schemas (true/false) carry no bounds to check
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref not in stack:  # a ref already on the stack is recursion
        target = resolve_ref(spec, ref)
        if target is None:
            report(pointer, f"unresolvable $ref {ref}")
        else:
            walk_schema(spec, target, ref, report, stack | {ref})
    for problem in schema_problems(schema):
        report(pointer, problem)
    for key in COMBINATORS:
        subs = schema.get(key)
        if isinstance(subs, list):
            for index, sub in enumerate(subs):
                walk_schema(spec, sub, f"{pointer}/{key}/{index}", report, stack)
    items = schema.get("items")
    if isinstance(items, list):  # OpenAPI 3.0 / draft-04 tuple form
        for index, sub in enumerate(items):
            walk_schema(spec, sub, f"{pointer}/items/{index}", report, stack)
    else:
        walk_schema(spec, items, f"{pointer}/items", report, stack)
    for key in PROPERTY_MAPS:
        props = schema.get(key)
        if isinstance(props, Mapping):
            for name, sub in props.items():
                walk_schema(spec, sub, f"{pointer}/{key}/{escape_token(str(name))}", report, stack)
    walk_schema(spec, schema.get("additionalProperties"), f"{pointer}/additionalProperties", report, stack)


# ------------------------------------------------------------------ operations


def _inputs(spec: Mapping[str, Any], path: str, item: Mapping[str, Any], method: str) -> Iterator[tuple[str, Any, str]]:
    """``(location, schema, pointer)`` for each parameter and request-body media type of one operation."""
    base = f"#/paths/{escape_token(path)}"
    operation = item[method]
    declared: list[tuple[Any, str]] = []
    for owner, params in ((base, item.get("parameters")), (f"{base}/{method}", operation.get("parameters"))):
        if isinstance(params, list):
            declared += [(p, f"{owner}/parameters/{i}") for i, p in enumerate(params)]
    by_key: dict[tuple[str, str], tuple[Mapping[str, Any], str]] = {}
    for raw, pointer in declared:  # an operation parameter overrides a path-level one with the same in/name
        param, pointer = _deref(spec, raw, pointer)
        if isinstance(param, Mapping):
            by_key[(str(param.get("in", "?")), str(param.get("name", "?")))] = (param, pointer)
    for (where, name), (param, pointer) in by_key.items():
        location = f"{where}[{name}]"
        if "schema" in param:
            yield location, param["schema"], f"{pointer}/schema"
        content = param.get("content")
        if isinstance(content, Mapping):
            for media, entry in content.items():
                if isinstance(entry, Mapping):
                    yield location, entry.get("schema"), f"{pointer}/content/{escape_token(media)}/schema"

    body, pointer = _deref(spec, operation.get("requestBody"), f"{base}/{method}/requestBody")
    content = body.get("content") if isinstance(body, Mapping) else None
    if isinstance(content, Mapping):
        for media, entry in content.items():
            if isinstance(entry, Mapping):
                yield f"body[{media}]", entry.get("schema"), f"{pointer}/content/{escape_token(media)}/schema"


def find_offenders(spec: Mapping[str, Any]) -> list[Offender]:
    """Every unbounded input schema of every operation, in path / method order, without duplicates."""
    found: dict[Offender, None] = {}
    paths = spec.get("paths")
    if not isinstance(paths, Mapping):
        return []
    for path in sorted(paths):
        item = paths[path]
        if not isinstance(item, Mapping):
            continue
        for method in HTTP_METHODS:
            if not isinstance(item.get(method), Mapping):
                continue
            for location, schema, pointer in _inputs(spec, path, item, method):

                def report(where: str, problem: str, _loc: str = location) -> None:
                    found[Offender(method.upper(), path, _loc, where, problem)] = None

                walk_schema(spec, schema, pointer, report)
    return list(found)


# ------------------------------------------------------------------ app schema


def app_schema(profile: str = "test") -> dict[str, Any]:
    """The app's OpenAPI schema, built offline: no database, no readiness checks, no real secrets."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from ddi_ai.api.app import build_app
    from ddi_ai.config.loader import load_config

    # A throwaway signing key: only the schema is needed, no token is ever issued.
    config = load_config(profile, env={"JWT_SECRET": secrets.token_urlsafe(48)})
    app = build_app(config, environ={}, readiness_checks=[])
    return app.openapi()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--schema", type=Path, help="check this OpenAPI JSON file instead of building the app")
    parser.add_argument("--profile", choices=["test", "dev"], default="test", help="config profile (default test)")
    args = parser.parse_args(argv)
    try:
        if args.schema is not None:
            spec = json.loads(args.schema.read_text(encoding="utf-8"))
        else:
            spec = app_schema(args.profile)
    except Exception as exc:  # noqa: BLE001 - report and exit 2; never print config values
        print(f"check_openapi_bounds: could not load the OpenAPI schema ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 2
    if not isinstance(spec, Mapping):
        print("check_openapi_bounds: the OpenAPI schema is not a JSON object", file=sys.stderr)
        return 2
    offenders = find_offenders(spec)
    for offender in offenders:
        print(offender)
    if offenders:
        print(f"check_openapi_bounds: {len(offenders)} unbounded input schema(s) (Req 19.4)", file=sys.stderr)
        return 1
    print("check_openapi_bounds: every request body and parameter is bounded")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
