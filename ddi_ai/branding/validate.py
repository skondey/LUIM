"""Validation of Org_Branding and User_Branding_Override submissions (design Part A steps 1-5).

A submission is a partial map of field names to values: an absent key leaves the stored value
unchanged, ``None`` clears it (unset) and any other value sets it (Req 21.4, 22.1).

1. Unknown names fail (``unknown_field``). In a user submission every Org-only name and every
   current Locked_Field fails, with or without a value, including ``None`` (decision c,
   Req 21.12).
2. Each non-null value is checked against its ``FieldSpec`` (Req 21.1, 22.1, 22.3). Text is
   NFC-normalised and stored normalised; colours are stored lower-case.
3. Brand_Asset references must name an existing, non-deleted asset of the same role and owner
   (``asset_unavailable``, one reason for missing and foreign assets, Req 22.11).
4. The would-be Effective_Branding (Req 22.6) is resolved without the Req 22.10 fallback and
   checked. Failing pairs whose colours all passed step 2 are reported together with the field
   problems (Req 22.7). An Org submission never looks at stored overrides (Property 6).
5. Any problem means HTTP 422 with :meth:`ValidationResult.body`; the caller saves nothing.

Every failing field is reported, one rule per field (Req 22.2). Messages never repeat the
submitted value. The would-be state is the stored settings with the submission applied, which
is what saving would store.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from ddi_ai.branding import text as text_rules
from ddi_ai.branding.contrast import normalise as normalise_colour
from ddi_ai.branding.fields import (
    COLOUR_FIELDS,
    FIELDS,
    ORG_ONLY,
    TOPIC_KEYS,
    USER_OVERRIDABLE,
    FieldKind,
    FieldSpec,
    is_colour,
)
from ddi_ai.branding.pairs import PairResult
from ddi_ai.branding.resolve import (
    LOCKED_FIELDS,
    EffectiveBranding,
    OrgBranding,
    pair_fields,
    resolve_effective,
    resolve_org,
)
from ddi_ai.security.errors import DEFAULT_MESSAGES, INVALID_INPUT

Level = Literal["org", "user"]
LEVEL_ORG: Level = "org"
LEVEL_USER: Level = "user"

# Rule codes (``rule`` in the 422 body). Text rules come from ``text.py``.
RULE_UNKNOWN_FIELD = "unknown_field"
RULE_ORG_ONLY_FIELD = "org_only_field"
RULE_LOCKED_FIELD = "locked_field"
RULE_INVALID_TYPE = "invalid_type"
RULE_INVALID_COLOUR = "invalid_colour"
RULE_FONT_NOT_ALLOWED = "font_not_allowed"
RULE_GLYPH_NOT_ALLOWED = "glyph_not_allowed"
RULE_TOO_FEW_ITEMS = "too_few_items"
RULE_TOO_MANY_ITEMS = "too_many_items"
RULE_DUPLICATE_ITEMS = "duplicate_items"
RULE_NOT_LOCKABLE = "not_lockable"
RULE_ASSET_UNAVAILABLE = "asset_unavailable"

_TEXT_MESSAGES: Mapping[str, str] = {
    text_rules.RULE_CONTROL_CHARS: "Must not contain control characters.",
    text_rules.RULE_TOO_SHORT: "Must be at least {min} characters.",
    text_rules.RULE_TOO_LONG: "Must be at most {max} characters.",
    text_rules.RULE_PLACEHOLDER: "Only the {{name}} placeholder is allowed.",
}

ASSET_REF_KEY = "asset_id"
OwnerKind = Literal["org", "user"]


@dataclass(frozen=True, slots=True)
class AssetInfo:
    """What validation needs to know about a ``brand_assets`` row."""

    owner_kind: OwnerKind
    owner_user_id: str | None
    role: str  # "logo", "brand_mark" or "hero_art"
    deleted: bool = False


def _no_assets(_asset_id: str) -> AssetInfo | None:
    return None


@dataclass(frozen=True, slots=True)
class ValidationContext:
    """Stored state and allow-lists a submission is checked against.

    ``org`` is the stored Org_Branding (``None`` when no row exists). ``override`` is the
    submitting user's stored override and is ignored for Org submissions. ``lookup_asset`` maps a
    canonical asset id to its row, or ``None`` when no such asset exists.
    """

    default: Mapping[str, Any]
    org: OrgBranding | None = None
    override: Mapping[str, Any] | None = None
    user_id: str | None = None
    allowed_fonts: Collection[str] = ()
    allowed_glyphs: Collection[str] = ()
    lookup_asset: Callable[[str], AssetInfo | None] = _no_assets

    def current_locks(self) -> frozenset[str]:
        if self.org is not None:
            return frozenset(self.org.locked_fields)
        return frozenset(self.default.get(LOCKED_FIELDS) or ())


@dataclass(frozen=True, slots=True)
class FieldProblem:
    name: str
    rule: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "rule": self.rule, "message": self.message}


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """Outcome of :func:`validate_submission`.

    ``values`` holds the normalised submitted values (``None`` for a clear) of the fields that
    passed steps 1-3. When :attr:`ok` is true, ``stored_values`` and ``stored_locks`` are what
    to save and ``effective`` is the resulting branding (Org-resolved for an Org submission).
    """

    level: Level
    problems: tuple[FieldProblem, ...]
    pairs: tuple[PairResult, ...]
    values: Mapping[str, Any]
    stored_values: Mapping[str, Any] = field(default_factory=dict)
    stored_locks: tuple[str, ...] = ()
    effective: EffectiveBranding | None = None

    @property
    def ok(self) -> bool:
        return not self.problems and not self.pairs

    def body(self) -> dict[str, Any]:
        """The 422 body: ``{"error", "message", "fields", "pairs"}`` (design Part A step 5)."""
        return {
            "error": INVALID_INPUT,
            "message": DEFAULT_MESSAGES[422],
            "fields": [problem.to_dict() for problem in self.problems],
            "pairs": [pair.to_dict() for pair in self.pairs],
        }


# --------------------------------------------------------- value checks


class ValueProblem(Exception):
    """One value breaks ``rule``. Raised by :func:`check_value`."""

    def __init__(self, rule: str, message: str) -> None:
        super().__init__(rule)
        self.rule = rule
        self.message = message


def _same_id(a: object, b: object) -> bool:
    """Compare user ids as UUIDs when both parse, else as strings."""
    try:
        return uuid.UUID(str(a)) == uuid.UUID(str(b))
    except ValueError:
        return str(a) == str(b)


def _text(value: Any, lo: int, hi: int, *, placeholders: bool = False, where: str = "") -> str:
    if not isinstance(value, str):
        raise ValueProblem(RULE_INVALID_TYPE, f"{where}Must be text.")
    rule = text_rules.text_problem(value, lo, hi, placeholders=placeholders)
    if rule is not None:
        raise ValueProblem(rule, where + _TEXT_MESSAGES[rule].format(min=lo, max=hi))
    return text_rules.normalise(value)


def _colour(value: Any, where: str = "") -> str:
    if not is_colour(value):
        raise ValueProblem(RULE_INVALID_COLOUR, f"{where}Must be # followed by six hexadecimal digits.")
    return normalise_colour(value)


def _list(value: Any, spec: FieldSpec) -> list[Any]:
    if not isinstance(value, list):
        raise ValueProblem(RULE_INVALID_TYPE, "Must be a list.")
    if spec.min_items is not None and len(value) < spec.min_items:
        raise ValueProblem(RULE_TOO_FEW_ITEMS, f"Must have at least {spec.min_items} items.")
    if spec.max_items is not None and len(value) > spec.max_items:
        raise ValueProblem(RULE_TOO_MANY_ITEMS, f"Must have at most {spec.max_items} items.")
    return value


def _topic(item: Any, index: int, spec: FieldSpec, glyphs: Collection[str]) -> dict[str, str]:
    where = f"Item {index + 1}: "
    if not isinstance(item, Mapping) or set(item) != TOPIC_KEYS:
        raise ValueProblem(RULE_INVALID_TYPE, f"{where}Must have exactly label, glyph and tint.")
    label = _text(item["label"], spec.item_min_len or 0, spec.item_max_len or 0, where=where)
    glyph = item["glyph"]
    if not isinstance(glyph, str) or glyph not in glyphs:
        raise ValueProblem(RULE_GLYPH_NOT_ALLOWED, f"{where}Glyph must be from the Allowed_Icon_Set.")
    return {"label": label, "glyph": glyph, "tint": _colour(item["tint"], where)}


def _asset(value: Any, name: str, level: Level, ctx: ValidationContext) -> dict[str, str]:
    if not isinstance(value, Mapping) or set(value) != {ASSET_REF_KEY} or not isinstance(value[ASSET_REF_KEY], str):
        raise ValueProblem(RULE_INVALID_TYPE, "Must be a Brand_Asset reference.")
    unavailable = ValueProblem(RULE_ASSET_UNAVAILABLE, "The Brand_Asset is not available.")
    try:
        asset_id = str(uuid.UUID(value[ASSET_REF_KEY]))
    except ValueError:
        raise unavailable from None
    info = ctx.lookup_asset(asset_id)
    if info is None or info.deleted or info.role != name:
        raise unavailable
    if level == LEVEL_ORG:
        if info.owner_kind != "org":
            raise unavailable
    elif (
        info.owner_kind != "user"
        or ctx.user_id is None
        or info.owner_user_id is None
        or not _same_id(info.owner_user_id, ctx.user_id)
    ):
        raise unavailable
    return {ASSET_REF_KEY: asset_id}


def _locks(value: Any) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueProblem(RULE_INVALID_TYPE, "Must be a list of field names.")
    if len(set(value)) != len(value):
        raise ValueProblem(RULE_DUPLICATE_ITEMS, "Must not repeat a field.")
    if not set(value) <= USER_OVERRIDABLE:
        raise ValueProblem(RULE_NOT_LOCKABLE, "Only user-overridable fields can be locked.")
    return list(value)


def check_value(name: str, value: Any, level: Level, ctx: ValidationContext) -> Any:
    """Steps 2 and 3 for one non-null value of a known field: the normalised value.

    Raises :class:`ValueProblem` naming the broken rule.
    """
    spec = FIELDS[name]
    kind = spec.kind
    if kind is FieldKind.TEXT:
        return _text(value, spec.min_len or 0, spec.max_len or 0, placeholders=spec.placeholders)
    if kind is FieldKind.BOOL:
        if not isinstance(value, bool):
            raise ValueProblem(RULE_INVALID_TYPE, "Must be true or false.")
        return value
    if kind is FieldKind.COLOUR:
        return _colour(value)
    if kind is FieldKind.FONT:
        if not isinstance(value, str) or value not in ctx.allowed_fonts:
            raise ValueProblem(RULE_FONT_NOT_ALLOWED, "Font must be from the Allowed_Font_List.")
        return value
    if kind is FieldKind.ASSET:
        return _asset(value, name, level, ctx)
    if kind is FieldKind.TEXT_LIST:
        items = _list(value, spec)
        return [
            _text(item, spec.item_min_len or 0, spec.item_max_len or 0, where=f"Item {i + 1}: ")
            for i, item in enumerate(items)
        ]
    if kind is FieldKind.TOPICS:
        items = _list(value, spec)
        return [_topic(item, i, spec, ctx.allowed_glyphs) for i, item in enumerate(items)]
    if kind is FieldKind.LOCKS:
        return _locks(value)
    raise AssertionError(f"unhandled field kind {kind}")  # pragma: no cover


# ----------------------------------------------------------- submission


def _apply(stored: Mapping[str, Any], accepted: Mapping[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(dict(stored))
    for name, value in accepted.items():
        if name == LOCKED_FIELDS:
            continue
        if value is None:
            out.pop(name, None)
        else:
            out[name] = copy.deepcopy(value)
    return out


def validate_submission(level: Level, fields: Mapping[str, Any], ctx: ValidationContext) -> ValidationResult:
    """Check a whole submission and report every failing field and Contrast_Pair."""
    if level not in (LEVEL_ORG, LEVEL_USER):
        raise ValueError(f"level must be 'org' or 'user', got {level!r}")
    if not isinstance(fields, Mapping):
        raise TypeError("fields must be a mapping of field names to values")

    locks_now = ctx.current_locks()
    problems: list[FieldProblem] = []
    accepted: dict[str, Any] = {}
    bad_values: set[str] = set()  # fields whose submitted value failed steps 2-3

    for name, value in fields.items():
        # Step 1: names.
        if not isinstance(name, str) or name not in FIELDS:
            problems.append(FieldProblem(str(name), RULE_UNKNOWN_FIELD, "Not a branding field."))
            continue
        if level == LEVEL_USER:
            if name in ORG_ONLY:
                problems.append(
                    FieldProblem(name, RULE_ORG_ONLY_FIELD, "Only the organisation branding can set this field.")
                )
                continue
            if name in locks_now:
                problems.append(FieldProblem(name, RULE_LOCKED_FIELD, "This field is locked by the organisation."))
                continue
        # Null clears (Req 21.4); locked_fields cleared means no lock.
        if value is None:
            accepted[name] = [] if name == LOCKED_FIELDS else None
            continue
        # Steps 2 and 3: value.
        try:
            accepted[name] = check_value(name, value, level, ctx)
        except ValueProblem as problem:
            problems.append(FieldProblem(name, problem.rule, problem.message))
            bad_values.add(name)

    # Step 4: the would-be branding, without the Req 22.10 fallback.
    if level == LEVEL_ORG:
        stored_org = ctx.org or OrgBranding({}, tuple(ctx.default.get(LOCKED_FIELDS) or ()))
        stored_values = _apply(stored_org.values, accepted)
        stored_locks = tuple(accepted.get(LOCKED_FIELDS, stored_org.locked_fields))
        effective = resolve_org(ctx.default, OrgBranding(stored_values, stored_locks), contrast_fallback=False)
    else:
        stored_values = _apply(ctx.override or {}, accepted)
        stored_locks = ()  # a user submission never changes locks
        effective = resolve_effective(ctx.default, ctx.org, stored_values, contrast_fallback=False)

    # Req 22.7: report only pairs whose colours are all well-formed. A pair computed from a
    # colour field whose submitted value failed step 2 is left out.
    bad_colours = bad_values & COLOUR_FIELDS
    pairs = tuple(result for result in effective.pair_failures if not pair_fields(result) & bad_colours)

    ok = not problems and not pairs
    return ValidationResult(
        level=level,
        problems=tuple(problems),
        pairs=pairs,
        values=accepted,
        stored_values=stored_values if ok else {},
        stored_locks=stored_locks if ok else (),
        effective=effective if ok else None,
    )


__all__ = [
    "AssetInfo",
    "FieldProblem",
    "LEVEL_ORG",
    "LEVEL_USER",
    "Level",
    "RULE_ASSET_UNAVAILABLE",
    "RULE_DUPLICATE_ITEMS",
    "RULE_FONT_NOT_ALLOWED",
    "RULE_GLYPH_NOT_ALLOWED",
    "RULE_INVALID_COLOUR",
    "RULE_INVALID_TYPE",
    "RULE_LOCKED_FIELD",
    "RULE_NOT_LOCKABLE",
    "RULE_ORG_ONLY_FIELD",
    "RULE_TOO_FEW_ITEMS",
    "RULE_TOO_MANY_ITEMS",
    "RULE_UNKNOWN_FIELD",
    "ValidationContext",
    "ValidationResult",
    "ValueProblem",
    "check_value",
    "validate_submission",
]
