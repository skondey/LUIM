"""Property 30: Cache key sensitivity (task 18.14).

For generated Visual_Plan inputs (beat narrations, research facts, Brand_Kit
version, planner prompt version, visual configuration) and rendered-Visual
inputs (Diagram_Spec or demo segment + cast, Brand_Kit version, course visual
identity, resolution, reduced-motion setting, pacing values, renderer version):

* the key is the same when every input is the same, including a fresh copy of
  the inputs and a different order of the order-independent mappings
  (research facts, configuration keys);
* changing any single input field to a different value changes the key.
"""

from __future__ import annotations

import copy
from typing import Any

from hypothesis import assume, given, settings
from hypothesis import strategies as st

from ddi_ai.cache.render_cache import visual_plan_cache_key, visual_render_cache_key

# Lone surrogates cannot be UTF-8 encoded and never occur in narration or specs.
_text = st.text(alphabet=st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=40)
_hex = st.text(alphabet="0123456789abcdef", min_size=64, max_size=64)
_ident = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-", min_size=1, max_size=12)

_visuals_config = st.fixed_dictionaries({
    "enabled": st.booleans(),
    "max_static_interval_s": st.floats(min_value=2.0, max_value=20.0, allow_nan=False),
    "max_sentences_per_beat": st.integers(min_value=1, max_value=6),
    "max_revise_attempts": st.integers(min_value=0, max_value=5),
    "caption_safe_area_pct": st.floats(min_value=10.0, max_value=25.0, allow_nan=False),
})  # fmt: skip

plan_inputs = st.fixed_dictionaries({
    "beat_narrations": st.lists(_text, min_size=1, max_size=5),
    "research_facts": st.dictionaries(_ident, _hex, max_size=4),
    "brand_kit_sha256": _hex,
    "planner_prompt_version": st.integers(min_value=1, max_value=50),
    "visuals_config": _visuals_config,
})  # fmt: skip

_common_render = {
    "brand_kit_sha256": _hex,
    "visual_identity": _ident,
    "resolution": st.tuples(st.integers(320, 3840), st.integers(240, 2160)),
    "reduced_motion": st.booleans(),
    "pacing_fingerprint": _hex,
    "render_version": st.integers(min_value=1, max_value=20),
}
render_inputs = st.one_of(
    st.fixed_dictionaries({**_common_render, "printed_spec": _text}),
    st.fixed_dictionaries({**_common_render, "demo_segment_id": _ident, "cast_sha256": _hex}),
)


def _reversed(mapping: dict[str, Any]) -> dict[str, Any]:
    return dict(reversed(list(mapping.items())))


@st.composite
def _changed_plan_field(draw: st.DrawFn, inputs: dict[str, Any]) -> tuple[str, Any]:
    """One Visual_Plan input field and a different value for it."""
    name = draw(st.sampled_from(sorted(inputs)))
    old = inputs[name]
    if name == "beat_narrations":
        how = draw(st.sampled_from(("edit", "append", "drop") if len(old) > 1 else ("edit", "append")))
        new = list(old)
        if how == "edit":
            k = draw(st.integers(0, len(old) - 1))
            new[k] = draw(_text.filter(lambda t, cur=old[k]: t != cur))
        elif how == "append":
            new.append(draw(_text))
        else:
            del new[draw(st.integers(0, len(old) - 1))]
    elif name == "research_facts":
        how = draw(st.sampled_from(("edit", "add", "drop") if old else ("add",)))
        new = dict(old)
        if how == "edit":
            k = draw(st.sampled_from(sorted(old)))
            new[k] = draw(_hex.filter(lambda h, cur=old[k]: h != cur))
        elif how == "add":
            new[draw(_ident.filter(lambda i: i not in old))] = draw(_hex)
        else:
            del new[draw(st.sampled_from(sorted(old)))]
    elif name == "visuals_config":
        key = draw(st.sampled_from(sorted(old)))
        new = {**old, key: draw(_visuals_config).get(key)}
        assume(new[key] != old[key])
    elif name == "planner_prompt_version":
        new = draw(st.integers(min_value=1, max_value=50).filter(lambda v: v != old))
    else:  # brand_kit_sha256
        new = draw(_hex.filter(lambda h: h != old))
    return name, new


@st.composite
def _changed_render_field(draw: st.DrawFn, inputs: dict[str, Any]) -> tuple[str, Any]:
    """One rendered-Visual input field and a different value for it."""
    name = draw(st.sampled_from(sorted(inputs)))
    old = inputs[name]
    if name == "reduced_motion":
        return name, not old
    strategy = {
        "brand_kit_sha256": _hex,
        "visual_identity": _ident,
        "resolution": _common_render["resolution"],
        "pacing_fingerprint": _hex,
        "render_version": _common_render["render_version"],
        "printed_spec": _text,
        "demo_segment_id": _ident,
        "cast_sha256": _hex,
    }[name]
    return name, draw(strategy.filter(lambda v: v != old))


# Feature: paid-access-security-and-assistant, Property 30: Cache key sensitivity
@settings(max_examples=100, deadline=None)
@given(inputs=plan_inputs, data=st.data())
def test_visual_plan_key_is_stable_and_sensitive_to_every_field(inputs: dict[str, Any], data: st.DataObject) -> None:
    """**Validates: Requirements 32.8**"""
    key = visual_plan_cache_key(**inputs)
    assert len(key) == 64 and int(key, 16) >= 0

    # Unchanged inputs: same key (fresh copy; order of facts and config keys does not matter).
    same = copy.deepcopy(inputs)
    same["research_facts"] = _reversed(same["research_facts"])
    same["visuals_config"] = _reversed(same["visuals_config"])
    assert visual_plan_cache_key(**same) == key

    name, value = data.draw(_changed_plan_field(inputs))
    assert visual_plan_cache_key(**{**inputs, name: value}) != key, name


# Feature: paid-access-security-and-assistant, Property 30: Cache key sensitivity
@settings(max_examples=100, deadline=None)
@given(inputs=render_inputs, data=st.data())
def test_rendered_visual_key_is_stable_and_sensitive_to_every_field(
    inputs: dict[str, Any], data: st.DataObject
) -> None:
    """**Validates: Requirements 32.8**"""
    key = visual_render_cache_key(**inputs)
    assert len(key) == 64
    assert visual_render_cache_key(**copy.deepcopy(inputs)) == key

    name, value = data.draw(_changed_render_field(inputs))
    assert visual_render_cache_key(**{**inputs, name: value}) != key, name


# Feature: paid-access-security-and-assistant, Property 30: Cache key sensitivity
@settings(max_examples=100, deadline=None)
@given(inputs=render_inputs)
def test_diagram_and_demo_sources_never_share_a_key(inputs: dict[str, Any]) -> None:
    """**Validates: Requirements 32.8**"""
    common = {k: v for k, v in inputs.items() if k in _common_render}
    spec_key = visual_render_cache_key(**common, printed_spec="seg-1")
    demo_key = visual_render_cache_key(**common, demo_segment_id="seg-1", cast_sha256="0" * 64)
    assert spec_key != demo_key
