"""Shared Hypothesis generators for the branding property tests (task 1.6).

Valid values are built from the ``ddi_ai.branding.fields`` registry, so every limit (code points,
item counts, kinds, levels) comes from one place. Invalid values start from a valid value and
change exactly one aspect of it (one code point too many, one control character, one bad hex
digit, one item too many, one foreign asset id, ...), so each one breaks exactly one known rule.

Stored values are in the form saving produces (NFC text, lower-case colours, canonical asset
ids). Submission values ("raw") may be decomposed text, upper-case colours and upper-case asset
ids, which validation normalises.

Colour generators lean on a small pool of palettes that pass the Contrast_Check as a whole
(``PALETTES``), because uniformly random Theme_Tokens almost never pass all Contrast_Pairs.
Random colours are still mixed in everywhere a property allows failing colours.
"""

from __future__ import annotations

import copy
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from hypothesis import assume
from hypothesis import strategies as st

from ddi_ai.branding import fields as f
from ddi_ai.branding import text as text_rules
from ddi_ai.branding.derive import derive_palette
from ddi_ai.branding.fields import FieldKind, FieldSpec
from ddi_ai.branding.pairs import check_pairs
from ddi_ai.branding.resolve import OrgBranding
from ddi_ai.branding.text import normalise
from ddi_ai.branding.validate import (
    LEVEL_ORG,
    LEVEL_USER,
    RULE_ASSET_UNAVAILABLE,
    RULE_DUPLICATE_ITEMS,
    RULE_FONT_NOT_ALLOWED,
    RULE_GLYPH_NOT_ALLOWED,
    RULE_INVALID_COLOUR,
    RULE_INVALID_TYPE,
    RULE_LOCKED_FIELD,
    RULE_NOT_LOCKABLE,
    RULE_ORG_ONLY_FIELD,
    RULE_TOO_FEW_ITEMS,
    RULE_TOO_MANY_ITEMS,
    RULE_UNKNOWN_FIELD,
    AssetInfo,
    Level,
    ValidationContext,
    ValueProblem,
    check_value,
    validate_submission,
)
from ddi_ai.config.schema import BrandingSection

REPO = Path(__file__).resolve().parents[2]
_DOC = json.loads((REPO / "config" / "branding" / "default.json").read_text("utf-8"))

# The committed Default_Branding leaves icon_owner empty until the operator fills it in at
# checkpoint 6; a valid Default_Branding needs 1-80 code points there (Req 21.1).
ICON_OWNER = "Test Owner"
REAL_DEFAULT: Mapping[str, Any] = MappingProxyType(
    {
        **_DOC["fields"],
        "icon_owner": _DOC["fields"]["icon_owner"] or ICON_OWNER,
        "locked_fields": list(_DOC["locked_fields"]),
    }
)

GLYPHS: tuple[str, ...] = tuple(
    json.loads((REPO / "config" / "branding" / "icon_set.json").read_text("utf-8"))["glyphs"]
)
FONTS: tuple[str, ...] = tuple(BrandingSection().allowed_fonts)

# Registry-ordered name lists (sampled_from needs a sequence; registry order keeps output stable).
OVERRIDABLE_ORDER: tuple[str, ...] = tuple(n for n in f.FIELDS if n in f.USER_OVERRIDABLE)
ORG_ONLY_ORDER: tuple[str, ...] = tuple(n for n in f.FIELDS if n in f.ORG_ONLY)
ALL_FIELDS: tuple[str, ...] = tuple(f.FIELDS)

# Rules about the field name rather than its value (validation step 1).
NAME_RULES: frozenset[str] = frozenset({RULE_UNKNOWN_FIELD, RULE_ORG_ONLY_FIELD, RULE_LOCKED_FIELD})


# --------------------------------------------------------------------------- #
# Brand_Assets
# --------------------------------------------------------------------------- #

USER_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OTHER_USER_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def _asset_id(group: int, index: int) -> str:
    return str(uuid.UUID(int=(group << 16) | index))


ROLES: tuple[str, ...] = f.ASSET_FIELDS
ORG_ASSETS: Mapping[str, str] = MappingProxyType({r: _asset_id(1, i) for i, r in enumerate(ROLES)})
USER_ASSETS: Mapping[str, str] = MappingProxyType({r: _asset_id(2, i) for i, r in enumerate(ROLES)})
OTHER_USER_ASSETS: Mapping[str, str] = MappingProxyType({r: _asset_id(3, i) for i, r in enumerate(ROLES)})
DELETED_ORG_ASSETS: Mapping[str, str] = MappingProxyType({r: _asset_id(4, i) for i, r in enumerate(ROLES)})
DELETED_USER_ASSETS: Mapping[str, str] = MappingProxyType({r: _asset_id(5, i) for i, r in enumerate(ROLES)})
MISSING_ASSET = _asset_id(9, 0)  # no brand_assets row

ASSETS: Mapping[str, AssetInfo] = MappingProxyType(
    {
        **{ORG_ASSETS[r]: AssetInfo("org", None, r) for r in ROLES},
        **{USER_ASSETS[r]: AssetInfo("user", USER_ID, r) for r in ROLES},
        **{OTHER_USER_ASSETS[r]: AssetInfo("user", OTHER_USER_ID, r) for r in ROLES},
        **{DELETED_ORG_ASSETS[r]: AssetInfo("org", None, r, deleted=True) for r in ROLES},
        **{DELETED_USER_ASSETS[r]: AssetInfo("user", USER_ID, r, deleted=True) for r in ROLES},
    }
)


def lookup_asset(asset_id: str) -> AssetInfo | None:
    return ASSETS.get(asset_id)


def context(
    default: Mapping[str, Any],
    org: OrgBranding | None = None,
    override: Mapping[str, Any] | None = None,
    user_id: str | None = USER_ID,
) -> ValidationContext:
    return ValidationContext(
        default=default,
        org=org,
        override=override,
        user_id=user_id,
        allowed_fonts=FONTS,
        allowed_glyphs=GLYPHS,
        lookup_asset=lookup_asset,
    )


# --------------------------------------------------------------------------- #
# Palettes that pass the Contrast_Check
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Palette:
    name: str
    tokens: Mapping[str, str]
    tints: tuple[str, ...]  # topic tints that pass Inspiration_Topic text (4.5:1) on this palette


_CANDIDATES: tuple[tuple[str, dict[str, str], tuple[str, ...]], ...] = (
    (
        "default",
        {name: REAL_DEFAULT[name] for name in f.THEME_TOKENS},
        tuple(topic["tint"] for topic in REAL_DEFAULT["inspiration_topics"]),
    ),
    (
        # The test Org palette of scripts/gen_contrast_vectors.py (a light theme).
        "test_org",
        {
            "background": "#f4f7fc",
            "panel": "#ffffff",
            "line": "#eef6fb",
            "text": "#0f172a",
            "muted": "#0423ba",
            "accent": "#081a45",
            "accent_2": "#0369a1",
        },
        ("#eef6fb", "#f5f3ff", "#effaf6", "#faf6f0"),
    ),
    (
        "contrast_dark",
        {
            "background": "#000000",
            "panel": "#111111",
            "line": "#444444",
            "text": "#ffffff",
            "muted": "#d0d0d0",
            "accent": "#ffd166",
            "accent_2": "#f4a261",
        },
        ("#1d3557", "#3a0ca3", "#2d6a4f", "#5a189a"),
    ),
    (
        "contrast_light",
        {
            "background": "#ffffff",
            "panel": "#f6f6f6",
            "line": "#cccccc",
            "text": "#111111",
            "muted": "#454545",
            "accent": "#0b4f8a",
            "accent_2": "#1d6fb8",
        },
        ("#e8f1fb", "#fdf2e9", "#eef7ee", "#f3e8fd"),
    ),
)


def _passing_palette(name: str, tokens: dict[str, str], tints: tuple[str, ...]) -> Palette | None:
    if check_pairs(derive_palette(tokens)):
        return None
    good = tuple(t for t in tints if not check_pairs(derive_palette(tokens, [t])))
    return Palette(name, MappingProxyType(dict(tokens)), good)


PALETTES: tuple[Palette, ...] = tuple(
    p for p in (_passing_palette(*candidate) for candidate in _CANDIDATES) if p is not None
)
if not PALETTES or PALETTES[0].name != "default":  # pragma: no cover - guarded by Table A tests
    raise RuntimeError(
        "The Default_Branding Theme_Tokens in config/branding/default.json fail the Contrast_Check; "
        "the branding property tests need a valid Default_Branding (see test_table_a_default_branding_pairs)"
    )

POOL_TOKENS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {name: tuple(dict.fromkeys(p.tokens[name] for p in PALETTES)) for name in f.THEME_TOKENS}
)
POOL_TINTS: tuple[str, ...] = tuple(dict.fromkeys(t for p in PALETTES for t in p.tints)) or (
    REAL_DEFAULT["background"],
)


# --------------------------------------------------------------------------- #
# Primitive values
# --------------------------------------------------------------------------- #

# Each unit is exactly one code point after NFC. Some are decomposed (raw length 2), so a text
# can be longer than its limit before NFC and still be valid (Req 22.3). No unit is a control
# character or a brace.
_UNITS: tuple[str, ...] = (
    "a", "Z", "q", "0", "7", " ", ".", "-", "'", "&",
    "é", "ß", "ø", "中", "😀",
    "e\u0301",  # NFC: U+00E9
    "A\u030a",  # NFC: U+00C5
    "\u212b",  # ANGSTROM SIGN, NFC: U+00C5
)
units = st.sampled_from(_UNITS)


def _lengths(lo: int, hi: int) -> st.SearchStrategy[int]:
    return st.one_of(st.just(lo), st.just(hi), st.integers(min_value=lo, max_value=hi))


@st.composite
def texts(draw: st.DrawFn, lo: int, hi: int, *, placeholders: bool = False) -> str:
    """Raw text of ``lo``..``hi`` code points after NFC, with no control characters.

    With ``placeholders`` the text may contain ``{name}`` (the only allowed placeholder).
    """
    n = draw(_lengths(lo, hi))
    k = draw(st.integers(min_value=0, max_value=min(n, 6)))
    head = draw(st.lists(units, min_size=k, max_size=k))
    filler = draw(units)
    parts = head + [filler] * (n - k)
    placeholder = text_rules.NAME_PLACEHOLDER
    if placeholders and n >= len(placeholder) and draw(st.booleans()):
        at = draw(st.integers(min_value=0, max_value=n - len(placeholder)))
        parts[at : at + len(placeholder)] = [placeholder]
    return "".join(parts)


def _hex(value: int, upper: bool) -> str:
    text = f"#{value:06x}"
    return text.upper() if upper else text


stored_colours = st.integers(min_value=0, max_value=0xFFFFFF).map(lambda v: f"#{v:06x}")
any_case_colours = st.builds(_hex, st.integers(min_value=0, max_value=0xFFFFFF), st.booleans())


def _any_case(colours: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
    return st.builds(lambda c, up: c.upper() if up else c, colours, st.booleans())


def _colours(name: str, *, biased: bool, raw: bool) -> st.SearchStrategy[str]:
    base = st.one_of(st.sampled_from(POOL_TOKENS[name]), stored_colours) if biased else stored_colours
    return _any_case(base) if raw else base


def _tints(*, biased: bool, raw: bool) -> st.SearchStrategy[str]:
    base = st.one_of(st.sampled_from(POOL_TINTS), stored_colours) if biased else stored_colours
    return _any_case(base) if raw else base


def topics(tints: st.SearchStrategy[str], *, raw: bool = False) -> st.SearchStrategy[dict[str, str]]:
    label = texts(f.TOPIC_LABEL_MIN, f.TOPIC_LABEL_MAX)
    if not raw:
        label = label.map(normalise)
    return st.fixed_dictionaries({"label": label, "glyph": st.sampled_from(GLYPHS), "tint": tints})


lock_lists = st.lists(st.sampled_from(OVERRIDABLE_ORDER), unique=True, max_size=8)


def _asset_refs(name: str, level: Level, *, raw: bool) -> st.SearchStrategy[dict[str, str]]:
    asset_id = (ORG_ASSETS if level == LEVEL_ORG else USER_ASSETS)[name]
    if not raw:
        return st.just({"asset_id": asset_id})
    return st.sampled_from(({"asset_id": asset_id}, {"asset_id": asset_id.upper()}))


def values_for(name: str, level: Level, *, raw: bool = False, biased: bool = True) -> st.SearchStrategy[Any]:
    """A valid value of ``name`` for ``level`` (stored form, or submission form when ``raw``)."""
    spec = f.FIELDS[name]
    kind = spec.kind
    if kind is FieldKind.TEXT:
        strategy = texts(spec.min_len or 0, spec.max_len or 0, placeholders=spec.placeholders)
        return strategy if raw else strategy.map(normalise)
    if kind is FieldKind.BOOL:
        return st.booleans()
    if kind is FieldKind.COLOUR:
        return _colours(name, biased=biased, raw=raw)
    if kind is FieldKind.FONT:
        return st.sampled_from(FONTS)
    if kind is FieldKind.ASSET:
        return _asset_refs(name, level, raw=raw)
    if kind is FieldKind.TEXT_LIST:
        item = texts(spec.item_min_len or 0, spec.item_max_len or 0)
        if not raw:
            item = item.map(normalise)
        return st.lists(item, min_size=spec.min_items or 0, max_size=spec.max_items)
    if kind is FieldKind.TOPICS:
        return st.lists(
            topics(_tints(biased=biased, raw=raw), raw=raw),
            min_size=spec.min_items or 0,
            max_size=spec.max_items,
        )
    if kind is FieldKind.LOCKS:
        return lock_lists
    raise AssertionError(f"unhandled field kind {kind}")  # pragma: no cover


# --------------------------------------------------------------------------- #
# Default_Branding, Org_Branding and overrides
# --------------------------------------------------------------------------- #


@st.composite
def valid_defaults(draw: st.DrawFn) -> dict[str, Any]:
    """A Default_Branding that the loader would accept: every field valid, every pair passing.

    Brand_Asset fields keep the committed ``{"file": ...}`` values. Colours come from one palette
    of ``PALETTES``; topic tints from that palette's passing tints.
    """
    palette = draw(st.sampled_from(PALETTES))
    out: dict[str, Any] = {}
    for name in f.VALUE_FIELDS:
        spec = f.FIELDS[name]
        if spec.kind is FieldKind.ASSET:
            out[name] = REAL_DEFAULT[name]
        elif spec.kind is FieldKind.COLOUR:
            out[name] = palette.tokens[name]
        elif spec.kind is FieldKind.TOPICS:
            generated = (
                st.lists(topics(st.sampled_from(palette.tints)), max_size=spec.max_items)
                if palette.tints
                else st.just([])
            )
            real_tints = {topic["tint"] for topic in REAL_DEFAULT[name]}
            if palette.name == "default" and real_tints <= set(palette.tints):
                out[name] = draw(st.one_of(st.just(REAL_DEFAULT[name]), generated))
            else:
                out[name] = draw(generated)
        else:
            out[name] = draw(st.one_of(st.just(REAL_DEFAULT[name]), values_for(name, LEVEL_ORG)))
    out["locked_fields"] = draw(st.one_of(st.just([]), lock_lists))
    return copy.deepcopy(out)


@st.composite
def any_defaults(draw: st.DrawFn) -> dict[str, Any]:
    """A Default_Branding whose colours may fail the Contrast_Check (for "any Default" properties)."""
    out = draw(valid_defaults())
    if draw(st.booleans()):
        for name in f.THEME_TOKENS:
            if draw(st.booleans()):
                out[name] = draw(stored_colours)
        if draw(st.booleans()):
            out["inspiration_topics"] = draw(st.lists(topics(stored_colours), max_size=4))
    return out


@st.composite
def org_values(draw: st.DrawFn, *, biased: bool = True, max_size: int = 12) -> dict[str, Any]:
    """Stored Org_Branding values: a subset of the value fields, each valid on its own."""
    names = draw(st.lists(st.sampled_from(f.VALUE_FIELDS), unique=True, max_size=max_size))
    return {name: draw(values_for(name, LEVEL_ORG, biased=biased)) for name in names}


# Lock lists as an Org_Branding row might hold them before cleaning: duplicates, Org-only and
# unknown names. Resolution keeps only lockable names, first seen first (resolve._clean_locks).
_junk_locks = st.lists(st.sampled_from((*ALL_FIELDS, "website", "")), max_size=8)


@st.composite
def any_orgs(draw: st.DrawFn) -> OrgBranding:
    """Any stored Org_Branding: valid values per field, any colours, possibly messy locks."""
    values = draw(org_values(biased=draw(st.booleans())))
    locks = draw(st.one_of(lock_lists, _junk_locks))
    return OrgBranding(values, tuple(locks))


@st.composite
def valid_orgs(draw: st.DrawFn, default: Mapping[str, Any]) -> OrgBranding:
    """An Org_Branding that passed validation against ``default``, in its stored form.

    The stored form is what :func:`validate_submission` says saving would store. If the drawn
    colours fail the Contrast_Check, the colour fields are dropped (the same Admin would have
    had to fix them before saving).
    """
    values = draw(org_values())
    if draw(st.booleans()):
        # Sometimes the Org replaces the whole palette, so colour variety survives validation.
        palette = draw(st.sampled_from(PALETTES))
        values.update(palette.tokens)
        if palette.tints:
            values["inspiration_topics"] = draw(st.lists(topics(st.sampled_from(palette.tints)), max_size=6))
        else:
            values.pop("inspiration_topics", None)
    locks = draw(lock_lists)
    ctx = context(default)
    result = validate_submission(LEVEL_ORG, {**values, "locked_fields": locks}, ctx)
    if not result.ok:
        values = {k: v for k, v in values.items() if k not in f.COLOUR_FIELDS}
        result = validate_submission(LEVEL_ORG, {**values, "locked_fields": locks}, ctx)
    assume(result.ok)
    return OrgBranding(copy.deepcopy(dict(result.stored_values)), tuple(result.stored_locks))


@st.composite
def stored_overrides(
    draw: st.DrawFn, *, biased: bool = True, org_only_junk: bool = False, max_size: int = 12
) -> dict[str, Any]:
    """A stored User_Branding_Override: user-overridable fields with valid values.

    Its colours are not checked against the current Org_Branding, as for an override saved
    before a later Org_Branding change (or before a field was locked). With ``org_only_junk``
    it also holds Org-only names, which resolution must ignore.
    """
    names = draw(st.lists(st.sampled_from(OVERRIDABLE_ORDER), unique=True, max_size=max_size))
    out = {name: draw(values_for(name, LEVEL_USER, biased=biased)) for name in names}
    if org_only_junk:
        for name in draw(st.lists(st.sampled_from(ORG_ONLY_ORDER), unique=True, max_size=3)):
            out[name] = draw(values_for(name, LEVEL_ORG))
    return out


@st.composite
def valid_states(draw: st.DrawFn) -> tuple[dict[str, Any], OrgBranding | None, dict[str, Any]]:
    """(valid Default_Branding, Org_Branding valid against it or ``None``, stored override)."""
    default = draw(valid_defaults())
    org = draw(st.one_of(st.none(), valid_orgs(default)))
    override = draw(stored_overrides())
    return default, org, override


@st.composite
def stored_contexts(draw: st.DrawFn) -> ValidationContext:
    """A valid stored state for the submitting user ``USER_ID``."""
    default, org, override = draw(valid_states())
    return context(default, org, override)


# --------------------------------------------------------------------------- #
# Field checks used by the completeness property
# --------------------------------------------------------------------------- #

_SPEC_CTX = context(REAL_DEFAULT)


def spec_problem(name: str, value: Any) -> str | None:
    """The Req 21.1 rule a resolved ``value`` of ``name`` breaks, or ``None``.

    Brand_Asset values are checked for their stored shapes only (``{"file": path}`` from the
    Default_Branding, ``{"asset_id": uuid}`` from Org_Branding or an override); ownership is a
    property of saving, not of resolution.
    """
    spec: FieldSpec = f.FIELDS[name]
    if spec.kind is FieldKind.ASSET:
        if isinstance(value, Mapping) and set(value) == {"file"}:
            return None if isinstance(value["file"], str) and value["file"] else "asset_file"
        if isinstance(value, Mapping) and set(value) == {"asset_id"} and isinstance(value["asset_id"], str):
            try:
                uuid.UUID(value["asset_id"])
            except ValueError:
                return "asset_id"
            return None
        return "asset_shape"
    try:
        check_value(name, value, LEVEL_ORG, _SPEC_CTX)
    except ValueProblem as problem:
        return problem.rule
    return None


# --------------------------------------------------------------------------- #
# Invalid values: one aspect of a valid value changed
# --------------------------------------------------------------------------- #

CONTROL_CHARS: tuple[str, ...] = ("\x00", "\x07", "\t", "\n", "\r", "\x1b", "\x1f", "\x7f", "\x85", "\x9f")
BAD_PLACEHOLDERS: tuple[str, ...] = ("{user}", "{}", "{Name}", "{{name}}", "{ name}", "{name }", "{first_name}")
_PLACEHOLDER_ROOM = max(len(p) for p in BAD_PLACEHOLDERS)
NOT_TEXT: tuple[Any, ...] = (42, 1.5, True, ["text"], {"text": "x"})
BAD_BOOLS: tuple[Any, ...] = ("true", "false", 1, 0, "", [])
BAD_FONTS: tuple[Any, ...] = tuple(
    x for x in ("Comic Sans MS", "dm sans", "DM Sans ", " Inter", "Helvetica", "", 12) if x not in FONTS
)
BAD_GLYPHS: tuple[Any, ...] = tuple(g for g in ("★", "x", "", "⌂⌂", " ⌂", 7, None) if g not in GLYPHS)
UNKNOWN_NAMES: tuple[str, ...] = ("website", "Product_Name", "product_name ", "logo_url", "theme", "__class__", "")


@st.composite
def invalid_texts(draw: st.DrawFn, lo: int, hi: int, *, placeholders: bool = False) -> tuple[Any, str]:
    options = [text_rules.RULE_TOO_LONG, text_rules.RULE_CONTROL_CHARS, RULE_INVALID_TYPE]
    if lo > 0:
        options.append(text_rules.RULE_TOO_SHORT)
    if placeholders and hi - _PLACEHOLDER_ROOM >= lo:
        options.append(text_rules.RULE_PLACEHOLDER)
    rule = draw(st.sampled_from(options))
    if rule == text_rules.RULE_TOO_LONG:
        return draw(texts(hi + 1, hi + 3, placeholders=placeholders)), rule
    if rule == text_rules.RULE_TOO_SHORT:
        return draw(texts(0, lo - 1)), rule
    if rule == text_rules.RULE_CONTROL_CHARS:
        base = draw(texts(lo, hi, placeholders=placeholders))
        at = draw(st.integers(min_value=0, max_value=len(base)))
        return base[:at] + draw(st.sampled_from(CONTROL_CHARS)) + base[at:], rule
    if rule == text_rules.RULE_PLACEHOLDER:
        base = draw(texts(lo, hi - _PLACEHOLDER_ROOM, placeholders=True))
        bad = draw(st.sampled_from(BAD_PLACEHOLDERS))
        return (bad + base if draw(st.booleans()) else base + bad), rule
    return draw(st.sampled_from(NOT_TEXT)), RULE_INVALID_TYPE


@st.composite
def malformed_colours(draw: st.DrawFn) -> Any:
    good = draw(any_case_colours)
    how = draw(st.integers(min_value=0, max_value=6))
    if how == 0:
        return good[1:]  # no "#"
    if how == 1:
        return good[:-1]  # five digits
    if how == 2:
        return good + draw(st.sampled_from("0aF"))  # seven digits
    if how == 3:
        at = draw(st.integers(min_value=1, max_value=6))
        return good[:at] + draw(st.sampled_from("gGzx -")) + good[at + 1 :]  # one bad digit
    if how == 4:
        return "#" + good[1:4]  # short form
    if how == 5:
        return draw(st.sampled_from((" " + good, good + " ", "\uff03" + good[1:])))
    return draw(st.sampled_from((0x123456, [good], {"hex": good})))  # not text


@st.composite
def invalid_text_lists(draw: st.DrawFn, spec: FieldSpec) -> tuple[Any, str]:
    lo, hi = spec.item_min_len or 0, spec.item_max_len or 0
    min_items, max_items = spec.min_items or 0, spec.max_items or 0
    options = ["too_many", "item", "type"] + (["too_few"] if min_items > 0 else [])
    choice = draw(st.sampled_from(options))
    item = texts(lo, hi)
    if choice == "too_many":
        n = max_items + draw(st.integers(min_value=1, max_value=2))
        return draw(st.lists(item, min_size=n, max_size=n)), RULE_TOO_MANY_ITEMS
    if choice == "too_few":
        return draw(st.lists(item, max_size=min_items - 1)), RULE_TOO_FEW_ITEMS
    if choice == "item":
        items = draw(st.lists(item, min_size=max(1, min_items), max_size=max_items))
        at = draw(st.integers(min_value=0, max_value=len(items) - 1))
        items[at], rule = draw(invalid_texts(lo, hi))
        return items, rule
    return draw(st.sampled_from(("One, Two", {"0": "One"}, 3))), RULE_INVALID_TYPE


@st.composite
def invalid_topic_lists(draw: st.DrawFn, spec: FieldSpec) -> tuple[Any, str]:
    max_items = spec.max_items or 0
    choice = draw(st.sampled_from(("too_many", "label", "glyph", "tint", "keys", "item_type", "type")))
    topic = topics(any_case_colours, raw=True)
    if choice == "too_many":
        n = max_items + draw(st.integers(min_value=1, max_value=2))
        return draw(st.lists(topic, min_size=n, max_size=n)), RULE_TOO_MANY_ITEMS
    if choice == "type":
        return draw(st.sampled_from(("Topics", {"label": "Topic", "glyph": GLYPHS[0], "tint": "#000000"}))), RULE_INVALID_TYPE
    items = draw(st.lists(topic, min_size=1, max_size=max_items))
    at = draw(st.integers(min_value=0, max_value=len(items) - 1))
    item: dict[str, Any] = dict(items[at])
    if choice == "label":
        item["label"], rule = draw(invalid_texts(spec.item_min_len or 0, spec.item_max_len or 0))
    elif choice == "glyph":
        item["glyph"], rule = draw(st.sampled_from(BAD_GLYPHS)), RULE_GLYPH_NOT_ALLOWED
    elif choice == "tint":
        item["tint"], rule = draw(malformed_colours()), RULE_INVALID_COLOUR
    elif choice == "keys":
        if draw(st.booleans()):
            del item[draw(st.sampled_from(sorted(f.TOPIC_KEYS)))]
        else:
            item["colour"] = "#000000"
        rule = RULE_INVALID_TYPE
    else:  # item_type
        items[at] = draw(st.sampled_from(("Topic", ["Topic", GLYPHS[0], "#000000"], 3)))
        return items, RULE_INVALID_TYPE
    items[at] = item
    return items, rule


@st.composite
def invalid_assets(draw: st.DrawFn, name: str, level: Level) -> tuple[Any, str]:
    if draw(st.booleans()):
        own = (ORG_ASSETS if level == LEVEL_ORG else USER_ASSETS)[name]
        shapes = (own, {"id": own}, {"asset_id": own, "role": name}, {"asset_id": 5}, [own])
        return draw(st.sampled_from(shapes)), RULE_INVALID_TYPE
    other_role = draw(st.sampled_from([r for r in ROLES if r != name]))
    if level == LEVEL_ORG:
        # A user's asset, a missing id, another role, a deleted asset, not an id.
        ids = (USER_ASSETS[name], OTHER_USER_ASSETS[name], MISSING_ASSET, ORG_ASSETS[other_role],
               DELETED_ORG_ASSETS[name], "not-a-uuid")
    else:
        # The Org's asset, another user's asset, a missing id, another role, deleted, not an id.
        ids = (ORG_ASSETS[name], OTHER_USER_ASSETS[name], MISSING_ASSET, USER_ASSETS[other_role],
               DELETED_USER_ASSETS[name], "not-a-uuid")
    return {"asset_id": draw(st.sampled_from(ids))}, RULE_ASSET_UNAVAILABLE


@st.composite
def invalid_locks(draw: st.DrawFn) -> tuple[Any, str]:
    choice = draw(st.sampled_from(("duplicate", "not_lockable", "type")))
    if choice == "duplicate":
        base = draw(st.lists(st.sampled_from(OVERRIDABLE_ORDER), unique=True, min_size=1, max_size=5))
        return base + [draw(st.sampled_from(base))], RULE_DUPLICATE_ITEMS
    if choice == "not_lockable":
        base = draw(st.lists(st.sampled_from(OVERRIDABLE_ORDER), unique=True, max_size=4))
        bad = draw(st.sampled_from((*ORG_ONLY_ORDER, *UNKNOWN_NAMES)))
        at = draw(st.integers(min_value=0, max_value=len(base)))
        return base[:at] + [bad] + base[at:], RULE_NOT_LOCKABLE
    return draw(st.sampled_from(("tagline", ["tagline", 3], {"tagline": True}))), RULE_INVALID_TYPE


def invalid_values(name: str, level: Level) -> st.SearchStrategy[tuple[Any, str]]:
    """``(value, rule)``: a value of ``name`` that breaks exactly ``rule`` in validation steps 2-3."""
    spec = f.FIELDS[name]
    kind = spec.kind
    if kind is FieldKind.TEXT:
        return invalid_texts(spec.min_len or 0, spec.max_len or 0, placeholders=spec.placeholders)
    if kind is FieldKind.BOOL:
        return st.sampled_from(BAD_BOOLS).map(lambda v: (v, RULE_INVALID_TYPE))
    if kind is FieldKind.COLOUR:
        return malformed_colours().map(lambda v: (v, RULE_INVALID_COLOUR))
    if kind is FieldKind.FONT:
        return st.sampled_from(BAD_FONTS).map(lambda v: (v, RULE_FONT_NOT_ALLOWED))
    if kind is FieldKind.ASSET:
        return invalid_assets(name, level)
    if kind is FieldKind.TEXT_LIST:
        return invalid_text_lists(spec)
    if kind is FieldKind.TOPICS:
        return invalid_topic_lists(spec)
    if kind is FieldKind.LOCKS:
        return invalid_locks()
    raise AssertionError(f"unhandled field kind {kind}")  # pragma: no cover


def any_values(name: str, level: Level) -> st.SearchStrategy[Any]:
    """Any submitted value of ``name``: a clear, a valid value or an invalid one."""
    return st.one_of(st.none(), values_for(name, level, raw=True), invalid_values(name, level).map(lambda p: p[0]))


unknown_names = st.one_of(st.sampled_from(UNKNOWN_NAMES), st.text(min_size=1, max_size=12)).filter(
    lambda name: name not in f.FIELDS
)


@st.composite
def invalid_entries(
    draw: st.DrawFn, level: Level, locks: frozenset[str], allowed: tuple[str, ...]
) -> tuple[str, Any, str]:
    """``(name, value, rule)`` for one invalid submission entry."""
    kinds = ["value", "unknown"] if allowed else ["unknown"]
    if level == LEVEL_USER:
        kinds.append("org_only")
        if locks:
            kinds.append("locked")
    kind = draw(st.sampled_from(kinds))
    if kind == "value":
        name = draw(st.sampled_from(allowed))
        value, rule = draw(invalid_values(name, level))
        return name, value, rule
    if kind == "org_only":
        name = draw(st.sampled_from(ORG_ONLY_ORDER))
        return name, draw(any_values(name, LEVEL_ORG)), RULE_ORG_ONLY_FIELD
    if kind == "locked":
        name = draw(st.sampled_from(sorted(locks)))
        return name, draw(any_values(name, LEVEL_USER)), RULE_LOCKED_FIELD
    value = draw(st.one_of(st.none(), st.text(max_size=5), st.integers()))
    return draw(unknown_names), value, RULE_UNKNOWN_FIELD


@dataclass(frozen=True)
class SubmissionCase:
    """A stored state and a submission with known invalid entries.

    ``expected`` maps every injected invalid entry to the rule it breaks; every other entry is
    valid. With ``contrast`` the submission sets ``text`` and ``background`` to the same colour,
    so the Contrast_Pair text on background fails with ratio 1.
    """

    level: Level
    ctx: ValidationContext
    submission: dict[str, Any]
    expected: dict[str, str]
    contrast: bool

    @property
    def bad_colour_fields(self) -> frozenset[str]:
        """Colour fields whose submitted value failed a value rule (steps 2-3)."""
        return frozenset(n for n, r in self.expected.items() if r not in NAME_RULES) & f.COLOUR_FIELDS


@st.composite
def submission_cases(draw: st.DrawFn, level: Level, *, require_invalid: bool = True) -> SubmissionCase:
    ctx = draw(stored_contexts())
    locks = ctx.current_locks()
    allowed = ALL_FIELDS if level == LEVEL_ORG else tuple(n for n in OVERRIDABLE_ORDER if n not in locks)

    # Valid entries: values that pass steps 1-3, or clears.
    submission: dict[str, Any] = {}
    if allowed:
        for name in draw(st.lists(st.sampled_from(allowed), unique=True, max_size=6)):
            submission[name] = draw(st.one_of(values_for(name, level, raw=True), st.none()))

    # A well-formed colour pair that fails the Contrast_Check.
    contrast_possible = level == LEVEL_ORG or not ({"text", "background"} & locks)
    contrast = contrast_possible and draw(st.booleans())
    if contrast:
        colour = draw(any_case_colours)
        submission["text"] = colour
        submission["background"] = draw(st.sampled_from((colour, colour.swapcase())))
    reserved = {"text", "background"} if contrast else set()

    # Invalid entries, each on its own field.
    expected: dict[str, str] = {}
    count = draw(st.integers(min_value=1 if require_invalid and not contrast else 0, max_value=4))
    for _ in range(count):
        name, value, rule = draw(invalid_entries(level, locks, allowed))
        if name in reserved or name in expected:
            continue
        submission[name] = value
        expected[name] = rule
    if require_invalid:
        assume(expected or contrast)
    return SubmissionCase(level, ctx, submission, expected, contrast)
