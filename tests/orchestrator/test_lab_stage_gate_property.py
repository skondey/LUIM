"""Property test: lab stage gate and order (luim-advisor-and-course-creation, task 2.5).

For any configured stage list, any Labs_Flag and any Lab_Options (each absent or valid), and
any ``include_labs`` value (absent, true or false):

* when the effective Labs_Flag is false, the selected stages contain no name from
  ``LAB_STAGES``;
* when the Labs_Flag is true, ``sandboxes`` is selected only when ``lab_options.sandboxes``
  is not false, ``demos`` only when ``lab_options.demos`` is not false, and every other
  configured stage is selected;
* the selected stages are the configured stages in ``EXECUTE_STAGES`` order, with no repeats;
* ``lab_skip_reasons`` reports exactly the configured lab stages that were not selected;
* ``include_labs`` in the run params does not change the selection.

``practice_exam`` is left out of the configured lists. ``run_stage_names`` adds it when
``certification.enabled`` is set, and that rule belongs to another property.

**Validates: Requirements 6.1, 6.5, 11.5, 11.8, 11.9**
"""

# Feature: luim-advisor-and-course-creation, Property 2: Lab stage gate and order
from __future__ import annotations

from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.config.schema import EXECUTE_STAGES
from ddi_ai.orchestrator.stages import (
    LAB_STAGES,
    PRACTICE_EXAM_STAGE,
    lab_skip_reasons,
    run_stage_names,
)

# Configured stages that the lab gate and order rule covers.
_GATED_STAGES: tuple[str, ...] = tuple(
    name for name in EXECUTE_STAGES if name != PRACTICE_EXAM_STAGE
)

# None means the key is absent from the run params.
_OPTIONAL_BOOL = st.one_of(st.none(), st.booleans())
_OPTIONAL_LAB_OPTIONS = st.one_of(
    st.none(),
    st.fixed_dictionaries(
        {},
        optional={"sandboxes": st.booleans(), "demos": st.booleans()},
    ),
)


@st.composite
def _run_setup(draw: st.DrawFn) -> tuple[list[str], Any, Any, Any]:
    """``(configured, labs, lab_options, include_labs)``. Duplicates and any order are allowed."""
    configured = draw(st.lists(st.sampled_from(_GATED_STAGES), max_size=len(_GATED_STAGES) * 2))
    labs = draw(_OPTIONAL_BOOL)
    lab_options = draw(_OPTIONAL_LAB_OPTIONS)
    include_labs = draw(_OPTIONAL_BOOL)
    return configured, labs, lab_options, include_labs


def _build_params(labs: Any, lab_options: Any, include_labs: Any) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if labs is not None:
        params["labs"] = labs
    if lab_options is not None:
        params["lab_options"] = dict(lab_options)
    if include_labs is not None:
        params["include_labs"] = include_labs
    return params


def _expected_stages(configured: list[str], labs: Any, lab_options: Any) -> list[str]:
    """The selection the rule describes, computed without the production helpers."""
    labs_on = labs is not False
    options = lab_options or {}
    selected: set[str] = set()
    for name in configured:
        if name == "sandboxes" or name == "demos":
            if labs_on and options.get(name) is not False:
                selected.add(name)
        else:
            selected.add(name)
    return [name for name in EXECUTE_STAGES if name in selected]


@settings(max_examples=100, deadline=None)
@given(setup=_run_setup())
def test_lab_stage_gate_and_order(setup: tuple[list[str], Any, Any, Any]) -> None:
    configured, labs, lab_options, include_labs = setup
    params = _build_params(labs, lab_options, include_labs)

    selected = run_stage_names(configured, params)

    # The selection matches the rule, in EXECUTE_STAGES order, with no repeats.
    assert selected == _expected_stages(configured, labs, lab_options)
    assert len(set(selected)) == len(selected)

    if labs is False:
        assert not set(selected) & set(LAB_STAGES)
    else:
        for name in LAB_STAGES:
            option_on = (lab_options or {}).get(name) is not False
            assert (name in selected) == (name in configured and option_on)

    # The stage log records exactly the configured lab stages that this run did not select.
    skipped = lab_skip_reasons(configured, params)
    expected_skipped = {name for name in LAB_STAGES if name in configured and name not in selected}
    assert set(skipped) == expected_skipped

    # include_labs does not change the selection, whatever its value or absence.
    without_key = _build_params(labs, lab_options, None)
    assert run_stage_names(configured, without_key) == selected
    for value in (True, False):
        assert run_stage_names(configured, {**without_key, "include_labs": value}) == selected
