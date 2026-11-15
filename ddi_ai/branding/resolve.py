"""Branding resolution (design Part A, "Branding resolution"; Req 21.2-21.8, 21.11, 22.10, 24.1, 24.2, 27.1).

Every function here is pure: it reads the Default_Branding fields, the stored Org_Branding and a
stored User_Branding_Override and returns new values. Nothing passed in is modified, and every
returned value is a copy, so a caller can never change a stored override through a result
(Property 1).

Rules, per Branding_Field:

- A Locked_Field resolves from the Org_Branding, else the Default_Branding. The stored override
  value is ignored but kept (Req 21.3).
- Otherwise a field set in the override wins, then a field set in the Org_Branding, then the
  Default_Branding (Req 21.2). Org-only fields never take an override value.
- A stored ``""`` or ``[]`` is a set value; only a missing key is unset (Req 21.11).
- ``hero_features`` and ``inspiration_topics`` resolve as whole lists (Req 21.2).

Contrast fallback (Req 22.10, decision d). When the resolved colours fail the Contrast_Check:

1. the colour fields (Theme_Tokens, ``inspiration_topics``) that a failing pair is computed from
   and that came from the upper level are resolved from the level below;
2. if pairs still fail, every colour field from the upper level is resolved from the level below.

For the Effective_Branding the upper level is the override and the level below is the
Org-resolved branding. ``resolve_org`` applies the same two steps to Org_Branding over the
Default_Branding, which only matters when a replaced Default_Branding makes stored Org colours
fail (design "Error Handling", startup). Validation passes ``contrast_fallback=False`` so that a
failing submission is reported instead of being repaired.

Brand_Asset values stay in their stored shapes (``{"asset_id": ...}`` for stored values,
``{"file": ...}`` for Default_Branding). The Branding_Service turns them into the response
shapes of the effective endpoint, because that needs the ``brand_assets`` rows.
"""

from __future__ import annotations

import copy
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal

from ddi_ai.branding.derive import DerivedPalette, derive_palette
from ddi_ai.branding.fields import (
    COLOUR_FIELDS,
    THEME_TOKENS,
    USER_OVERRIDABLE,
    VALUE_FIELDS,
)
from ddi_ai.branding.pairs import TOPIC_TINT_PREFIX, PairResult, check_pairs

Source = Literal["user", "org", "default"]
SOURCE_USER: Source = "user"
SOURCE_ORG: Source = "org"
SOURCE_DEFAULT: Source = "default"

LOCKED_FIELDS = "locked_fields"

# Colour fields in report order: the Theme_Tokens of Req 3.3, then inspiration_topics.
COLOUR_FIELD_ORDER: tuple[str, ...] = (*THEME_TOKENS, "inspiration_topics")
if set(COLOUR_FIELD_ORDER) != COLOUR_FIELDS:  # pragma: no cover - registry and order must agree
    raise RuntimeError("COLOUR_FIELD_ORDER does not match fields.COLOUR_FIELDS")

# The 16 public fields of Req 24.1, in that order.
PUBLIC_FIELDS: tuple[str, ...] = (
    "product_name",
    "wordmark_dot",
    "logo",
    "logo_alt",
    "brand_mark",
    "brand_mark_alt",
    *THEME_TOKENS,
    "font_body",
    "font_heading",
    "font_wordmark",
)

# Certificate branding (Req 17.2, decision e): Wordmark and Tagline, Org-resolved.
CERTIFICATE_FIELDS: tuple[str, ...] = ("product_name", "wordmark_dot", "tagline")

# Render_Branding_Snapshot fields (Req 27.1), Org-resolved.
RENDER_FIELDS: tuple[str, ...] = (
    "product_name",
    "tagline",
    "logo",
    "brand_mark",
    "accent",
    "accent_2",
    "background",
    "text",
    "font_heading",
    "font_body",
    "use_subject_themes",
)

# Theme_Tokens each DerivedPalette role is computed from (derive.py formulas, including the
# fallbacks used when the Req 29.2 procedure finds no passing lightness). A failing pair is
# attributed to every colour field either of its roles reads (Req 22.10 step 1).
ROLE_TOKENS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "background": frozenset({"background"}),
        "panel": frozenset({"panel"}),
        "line": frozenset({"line"}),
        "text": frozenset({"text"}),
        "muted": frozenset({"muted"}),
        "accent": frozenset({"accent"}),
        "accent_2": frozenset({"accent_2"}),
        "chrome": frozenset({"background"}),
        "panel_to": frozenset({"panel", "background", "text", "muted", "accent"}),
        "hover": frozenset({"background", "line"}),
        "nav_text": frozenset({"muted", "text"}),
        "label": frozenset({"muted", "background"}),
        "label_panel": frozenset({"muted", "panel"}),
        "field_border": frozenset({"line", "panel", "muted"}),
        "on_accent": frozenset({"background", "text", "accent", "accent_2"}),
        "active_from": frozenset({"accent_2", "background"}),
        "active_to": frozenset({"background", "line"}),
        "active_text": frozenset({"text", "accent", "accent_2", "background", "line"}),
        "active_border": frozenset({"accent_2", "background"}),
        "progress_track": frozenset({"line"}),
        "focus": frozenset({"accent"}),
        "toast_bg": frozenset({"text", "accent"}),
        "danger": frozenset({"panel", "text"}),
    }
)


def role_fields(role: str) -> frozenset[str]:
    """Colour fields a palette role (or ``inspiration_topics[i].tint``) is computed from."""
    if role.startswith(f"{TOPIC_TINT_PREFIX}["):
        return frozenset({"inspiration_topics"})
    return ROLE_TOKENS[role]


def pair_fields(result: PairResult) -> frozenset[str]:
    """Colour fields the two colours of a Contrast_Pair result are computed from."""
    return role_fields(result.foreground) | role_fields(result.background)


# ------------------------------------------------------------------- inputs


@dataclass(frozen=True, slots=True)
class OrgBranding:
    """The stored Org_Branding row: set fields only, plus ``locked_fields``."""

    values: Mapping[str, Any] = field(default_factory=dict)
    locked_fields: Sequence[str] = ()


@dataclass(frozen=True, slots=True)
class ResolvedField:
    value: Any
    source: Source

    def to_dict(self) -> dict[str, Any]:
        return {"value": copy.deepcopy(self.value), "source": self.source}


@dataclass(frozen=True, slots=True)
class EffectiveBranding:
    """Resolved branding: a value and a source for every Branding_Field (Req 24.2).

    ``replaced_colour_fields`` lists override fields resolved from the Org-resolved branding
    under Req 22.10. ``org_replaced_colour_fields`` lists Org_Branding fields resolved from the
    Default_Branding because the stored Org colours fail against the current Default_Branding.
    ``pair_failures`` is empty unless the fallback was switched off or the Default_Branding itself
    fails (which the loader prevents).
    """

    values: Mapping[str, Any]
    sources: Mapping[str, Source]
    override: Mapping[str, Any]
    locked_fields: tuple[str, ...]
    replaced_colour_fields: tuple[str, ...]
    org_replaced_colour_fields: tuple[str, ...]
    palette: DerivedPalette
    pair_failures: tuple[PairResult, ...]

    def value(self, name: str) -> Any:
        """A copy of the resolved value of ``name``."""
        return copy.deepcopy(self.values[name])

    def resolved(self, name: str) -> ResolvedField:
        return ResolvedField(copy.deepcopy(self.values[name]), self.sources[name])

    @property
    def override_fields(self) -> tuple[str, ...]:
        """Fields set in the stored override, in registry order."""
        return tuple(name for name in VALUE_FIELDS if name in self.override)

    def fields_dict(self) -> dict[str, dict[str, Any]]:
        """``{name: {"value", "source"}}`` for every Branding_Field, in registry order."""
        return {name: self.resolved(name).to_dict() for name in self.values}

    def to_dict(self) -> dict[str, Any]:
        """The effective-endpoint body without ``version`` and ``default_version``.

        Brand_Asset values are in their stored shapes; the service presents them.
        """
        return {
            "fields": self.fields_dict(),
            "override": copy.deepcopy(dict(self.override)),
            "locked_fields": list(self.locked_fields),
            "replaced_colour_fields": list(self.replaced_colour_fields),
        }


# ---------------------------------------------------------------- helpers


def _require_default(default: Mapping[str, Any]) -> None:
    missing = [name for name in VALUE_FIELDS if name not in default]
    if missing:
        raise ValueError("Default_Branding is missing fields: " + ", ".join(missing))


def _default_locks(default: Mapping[str, Any]) -> tuple[str, ...]:
    return _clean_locks(default.get(LOCKED_FIELDS) or ())


def _clean_locks(locks: Iterable[Any]) -> tuple[str, ...]:
    """Lockable names in first-seen order; anything else is ignored."""
    out: list[str] = []
    for name in locks:
        if isinstance(name, str) and name in USER_OVERRIDABLE and name not in out:
            out.append(name)
    return tuple(out)


def _palette(values: Mapping[str, Any]) -> DerivedPalette:
    return derive_palette({name: values[name] for name in THEME_TOKENS}, values["inspiration_topics"])


def _ordered_colours(names: Collection[str]) -> tuple[str, ...]:
    return tuple(name for name in COLOUR_FIELD_ORDER if name in names)


def _contrast_fallback(
    values: dict[str, Any],
    sources: dict[str, Source],
    upper: frozenset[str],
    lower_values: Mapping[str, Any],
    lower_sources: Mapping[str, Source],
) -> tuple[tuple[str, ...], DerivedPalette, tuple[PairResult, ...]]:
    """Req 22.10 steps 1 and 2. ``upper`` holds the colour fields that may be replaced.

    ``values`` and ``sources`` are updated in place; returns the replaced fields, the final
    palette and the pairs that still fail.
    """
    palette = _palette(values)
    failures = tuple(check_pairs(palette))
    replaced: set[str] = set()

    def replace(names: Iterable[str]) -> None:
        for name in names:
            values[name] = copy.deepcopy(lower_values[name])
            sources[name] = lower_sources[name]
            replaced.add(name)

    if failures and upper:
        step1 = set().union(*(pair_fields(f) for f in failures)) & upper
        if step1:
            replace(step1)
            palette = _palette(values)
            failures = tuple(check_pairs(palette))
        if failures:
            rest = upper - replaced
            if rest:
                replace(rest)
                palette = _palette(values)
                failures = tuple(check_pairs(palette))
    return _ordered_colours(replaced), palette, failures


# ------------------------------------------------------------- resolution


def resolve_org(
    default: Mapping[str, Any],
    org: OrgBranding | None = None,
    *,
    contrast_fallback: bool = True,
) -> EffectiveBranding:
    """Org-resolved branding: Org_Branding value when set, else Default_Branding.

    ``default`` maps every value field to its Default_Branding value; a ``locked_fields`` key, if
    present, gives the locks used when there is no Org_Branding row. Sources are ``org`` or
    ``default``; no override takes part.
    """
    _require_default(default)
    org_values = org.values if org is not None else {}
    values: dict[str, Any] = {}
    sources: dict[str, Source] = {}
    for name in VALUE_FIELDS:
        if name in org_values:
            values[name], sources[name] = copy.deepcopy(org_values[name]), SOURCE_ORG
        else:
            values[name], sources[name] = copy.deepcopy(default[name]), SOURCE_DEFAULT
    if org is not None:
        locks, lock_source = _clean_locks(org.locked_fields), SOURCE_ORG
    else:
        locks, lock_source = _default_locks(default), SOURCE_DEFAULT
    values[LOCKED_FIELDS], sources[LOCKED_FIELDS] = list(locks), lock_source

    if contrast_fallback:
        upper = frozenset(name for name in COLOUR_FIELDS if sources[name] == SOURCE_ORG)
        default_sources = {name: SOURCE_DEFAULT for name in VALUE_FIELDS}
        replaced, palette, failures = _contrast_fallback(values, sources, upper, default, default_sources)
    else:
        palette = _palette(values)
        replaced, failures = (), tuple(check_pairs(palette))

    return EffectiveBranding(
        values=MappingProxyType(values),
        sources=MappingProxyType(sources),
        override=MappingProxyType({}),
        locked_fields=locks,
        replaced_colour_fields=(),
        org_replaced_colour_fields=replaced,
        palette=palette,
        pair_failures=failures,
    )


def resolve_effective(
    default: Mapping[str, Any],
    org: OrgBranding | None = None,
    override: Mapping[str, Any] | None = None,
    *,
    contrast_fallback: bool = True,
) -> EffectiveBranding:
    """A user's Effective_Branding (Req 21.2, 21.3, 21.8, 21.11, 22.10, 24.2).

    ``override`` holds the stored override's set fields. Entries for Org-only or unknown names
    are ignored; Locked_Fields keep their stored value but resolve from the Org-resolved branding.

    ``contrast_fallback`` switches the Req 22.10 fallback for override colours. The Org-resolved
    level below always uses its own fallback, because it is the branding the user would get.
    """
    org_resolved = resolve_org(default, org)
    stored = copy.deepcopy(dict(override or {}))
    locks = frozenset(org_resolved.locked_fields)

    values = {name: copy.deepcopy(org_resolved.values[name]) for name in org_resolved.values}
    sources = dict(org_resolved.sources)
    for name in VALUE_FIELDS:
        if name in USER_OVERRIDABLE and name not in locks and name in stored:
            values[name], sources[name] = copy.deepcopy(stored[name]), SOURCE_USER

    if contrast_fallback:
        upper = frozenset(name for name in COLOUR_FIELDS if sources[name] == SOURCE_USER)
        replaced, palette, failures = _contrast_fallback(
            values, sources, upper, org_resolved.values, org_resolved.sources
        )
    else:
        palette = _palette(values)
        replaced, failures = (), tuple(check_pairs(palette))

    return EffectiveBranding(
        values=MappingProxyType(values),
        sources=MappingProxyType(sources),
        override=MappingProxyType(stored),
        locked_fields=org_resolved.locked_fields,
        replaced_colour_fields=replaced,
        org_replaced_colour_fields=org_resolved.org_replaced_colour_fields,
        palette=palette,
        pair_failures=failures,
    )


# ------------------------------------------------------------------ views


def public_view(default: Mapping[str, Any], org: OrgBranding | None = None) -> dict[str, Any]:
    """The 16 public fields of Req 24.1, Org-resolved, values only. No override takes part."""
    resolved = resolve_org(default, org)
    return {name: resolved.value(name) for name in PUBLIC_FIELDS}


def certificate_view(default: Mapping[str, Any], org: OrgBranding | None = None) -> dict[str, Any]:
    """``product_name``, ``wordmark_dot`` and ``tagline``, Org-resolved (Req 17.2, decision e)."""
    resolved = resolve_org(default, org)
    return {name: resolved.value(name) for name in CERTIFICATE_FIELDS}


def render_fields(default: Mapping[str, Any], org: OrgBranding | None = None) -> dict[str, ResolvedField]:
    """The Render_Branding_Snapshot fields of Req 27.1, Org-resolved, with their sources.

    The source tells the snapshot whether the Logo and Brand_Mark are ``default`` or ``org``.
    """
    resolved = resolve_org(default, org)
    return {name: resolved.resolved(name) for name in RENDER_FIELDS}


__all__ = [
    "CERTIFICATE_FIELDS",
    "COLOUR_FIELD_ORDER",
    "EffectiveBranding",
    "OrgBranding",
    "PUBLIC_FIELDS",
    "RENDER_FIELDS",
    "ROLE_TOKENS",
    "ResolvedField",
    "SOURCE_DEFAULT",
    "SOURCE_ORG",
    "SOURCE_USER",
    "Source",
    "certificate_view",
    "pair_fields",
    "public_view",
    "render_fields",
    "resolve_effective",
    "resolve_org",
    "role_fields",
]
