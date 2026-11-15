"""Task 1.6: property tests for branding resolution (design Part A, "Branding resolution").

- Property 1: Effective_Branding completeness.
- Property 2: Per-field resolution.
- Property 10: Public and certificate views exclude overrides.

The generators live in ``tests/branding/strategies.py``. The example tests of task 1.5 are in
``tests/branding/test_resolve_validate.py``.
"""

from __future__ import annotations

import copy
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.branding import fields as f
from ddi_ai.branding.derive import derive_palette
from ddi_ai.branding.pairs import check_pairs
from ddi_ai.branding.resolve import (
    OrgBranding,
    certificate_view,
    public_view,
    resolve_effective,
    resolve_org,
)
from tests.branding.strategies import (
    any_defaults,
    any_orgs,
    spec_problem,
    stored_overrides,
    valid_states,
)

SLOW = [HealthCheck.too_slow, HealthCheck.data_too_large, HealthCheck.filter_too_much]

# Req 24.1, in that order: the only fields of the public branding response.
REQ_24_1_FIELDS: tuple[str, ...] = (
    "product_name",
    "wordmark_dot",
    "logo",
    "logo_alt",
    "brand_mark",
    "brand_mark_alt",
    "background",
    "panel",
    "line",
    "text",
    "muted",
    "accent",
    "accent_2",
    "font_body",
    "font_heading",
    "font_wordmark",
)
# Req 17.2 and decision e: the certificate shows the Org-resolved Wordmark and Tagline.
CERTIFICATE_FIELDS: tuple[str, ...] = ("product_name", "wordmark_dot", "tagline")


def _org_snapshot(org: OrgBranding | None) -> Any:
    return None if org is None else (copy.deepcopy(dict(org.values)), tuple(org.locked_fields))


def _expected_locks(default: dict[str, Any], org: OrgBranding | None) -> tuple[str, ...]:
    """Lockable names of the stored locks, first seen first; anything else is ignored."""
    raw = org.locked_fields if org is not None else (default.get("locked_fields") or ())
    return tuple(dict.fromkeys(n for n in raw if isinstance(n, str) and n in f.USER_OVERRIDABLE))


# --------------------------------------------------------------------------- #
# Property 1
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 1: Effective_Branding completeness
@settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
@given(state=valid_states())
def test_property_1_effective_branding_completeness(
    state: tuple[dict[str, Any], OrgBranding | None, dict[str, Any]],
) -> None:
    """**Validates: Requirements 3.9, 21.7, 22.4, 22.5, 22.10**"""
    default, org, override = state
    stored_override = copy.deepcopy(override)
    stored_org = _org_snapshot(org)
    stored_default = copy.deepcopy(default)

    eff = resolve_effective(default, org, override)

    # A value and a source for every Branding_Field, each meeting its Req 21.1 constraint.
    assert set(eff.values) == set(f.FIELDS)
    assert set(eff.sources) == set(f.FIELDS)
    for name in f.FIELDS:
        assert spec_problem(name, eff.values[name]) is None, (name, eff.sources[name], eff.values[name])

    # Every rendered Contrast_Pair meets its required ratio (Req 22.4, 22.5, 22.10).
    assert eff.pair_failures == ()
    tokens = {name: eff.values[name] for name in f.THEME_TOKENS}
    palette = derive_palette(tokens, eff.values["inspiration_topics"])
    assert eff.palette == palette
    assert check_pairs(palette) == []

    # Replaced fields are colour fields that the override sets; they no longer come from it.
    replaced = eff.replaced_colour_fields
    assert len(set(replaced)) == len(replaced)
    for name in replaced:
        assert name in f.COLOUR_FIELDS, name
        assert name in override, name
        assert name not in eff.locked_fields, name
        assert eff.sources[name] != "user", name

    # The stored override (and every other input) is unchanged by resolution, and is reported
    # as stored, including values that are ignored or replaced (Req 21.3, 21.7).
    assert override == stored_override
    assert dict(eff.override) == stored_override
    assert _org_snapshot(org) == stored_org
    assert default == stored_default

    # Results are copies: changing one never reaches the stored override.
    for name in ("hero_features", "inspiration_topics"):
        copied = eff.value(name)
        copied.append("changed")
        assert eff.values[name] != copied
    exported = eff.to_dict()
    exported["override"]["product_name"] = "changed"
    assert override == stored_override


# --------------------------------------------------------------------------- #
# Property 2
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 2: Per-field resolution
@settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
@given(
    default=any_defaults(),
    org=st.one_of(st.none(), any_orgs()),
    override=stored_overrides(biased=True, org_only_junk=True),
    fallback=st.booleans(),
)
def test_property_2_per_field_resolution(
    default: dict[str, Any],
    org: OrgBranding | None,
    override: dict[str, Any],
    fallback: bool,
) -> None:
    """**Validates: Requirements 10.10, 21.2, 21.3, 21.4, 21.8, 21.11, 25.5**"""
    org_values = dict(org.values) if org is not None else {}
    org_res = resolve_org(default, org)
    eff = resolve_effective(default, org, override, contrast_fallback=fallback)

    # Locked_Fields: the stored locks, cleaned; reported with the level they came from.
    locks = _expected_locks(default, org)
    assert org_res.locked_fields == locks
    assert eff.locked_fields == locks
    lock_source = "org" if org is not None else "default"
    assert (eff.values["locked_fields"], eff.sources["locked_fields"]) == (list(locks), lock_source)

    # Org-resolved level: the Org_Branding value when set (including "" and []), else the
    # Default_Branding value. Org colours are resolved from the Default only under Req 22.10.
    org_replaced = set(org_res.org_replaced_colour_fields)
    assert org_replaced <= f.COLOUR_FIELDS & set(org_values)
    for name in f.VALUE_FIELDS:
        if name in org_replaced:
            expected = (default[name], "default")
        elif name in org_values:
            expected = (org_values[name], "org")
        else:
            expected = (default[name], "default")
        assert (org_res.values[name], org_res.sources[name]) == expected, name

    # Effective level: the override value when set there, overridable and not locked (and not
    # replaced under Property 1), else the Org-resolved value with its source.
    takes_override = {
        name for name in override if name in f.USER_OVERRIDABLE and name not in locks
    }
    replaced = set(eff.replaced_colour_fields)
    if not fallback:
        assert replaced == set()
    assert replaced <= f.COLOUR_FIELDS & takes_override
    for name in f.VALUE_FIELDS:
        if name in takes_override and name not in replaced:
            expected = (override[name], "user")
        else:
            expected = (org_res.values[name], org_res.sources[name])
        assert (eff.values[name], eff.sources[name]) == expected, name

    # Org-only fields (assistant_name, milestone_default, icon_owner, ...) never take an
    # override value, even when a stored override holds one (Req 10.10, 21.8).
    for name in f.ORG_ONLY:
        assert eff.sources[name] != "user", name

    # A stored "" or [] is a set value (Req 21.11): it resolves to that empty value.
    for name in takes_override - replaced:
        if override[name] in ("", []):
            assert eff.values[name] == override[name] and eff.sources[name] == "user", name

    # The Org-resolved level under the override is the one the Org would get on its own.
    assert eff.org_replaced_colour_fields == org_res.org_replaced_colour_fields


# --------------------------------------------------------------------------- #
# Property 10
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 10: Public and certificate views exclude overrides
@settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
@given(
    default=any_defaults(),
    org=st.one_of(st.none(), any_orgs()),
    overrides=st.lists(stored_overrides(org_only_junk=True, max_size=8), max_size=3),
)
def test_property_10_public_and_certificate_views_exclude_overrides(
    default: dict[str, Any],
    org: OrgBranding | None,
    overrides: list[dict[str, Any]],
) -> None:
    """**Validates: Requirements 17.2, 24.1, 26.1**"""
    org_res = resolve_org(default, org)
    public = public_view(default, org)
    certificate = certificate_view(default, org)

    # Exactly the 16 fields of Req 24.1, in order, with Org-resolved values.
    assert tuple(public) == REQ_24_1_FIELDS
    assert len(public) == 16
    assert public == {name: org_res.values[name] for name in REQ_24_1_FIELDS}

    # Certificate branding: product_name, wordmark_dot and tagline, Org-resolved.
    assert tuple(certificate) == CERTIFICATE_FIELDS
    assert certificate == {name: org_res.values[name] for name in CERTIFICATE_FIELDS}

    # Both equal the branding of a user with no override at all.
    plain = resolve_effective(default, org, None)
    assert public == {name: plain.values[name] for name in REQ_24_1_FIELDS}
    assert certificate == {name: plain.values[name] for name in CERTIFICATE_FIELDS}

    for override in overrides:
        eff = resolve_effective(default, org, override)
        # Where the override wins in the user's own branding with a different value, the views
        # still show the Org-resolved value.
        for name in (*REQ_24_1_FIELDS, *CERTIFICATE_FIELDS):
            if eff.sources[name] == "user" and eff.values[name] != org_res.values[name]:
                view = public if name in public else certificate
                assert view[name] != eff.values[name], name
                assert view[name] == org_res.values[name], name

    # Resolving any number of overrides changes neither view, and the views are copies.
    assert public_view(default, org) == public
    assert certificate_view(default, org) == certificate
    changed = public_view(default, org)
    changed["logo"] = {"asset_id": "changed"}
    changed["product_name"] = "changed"
    assert public_view(default, org) == public
