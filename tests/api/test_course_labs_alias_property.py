"""Property test: lab switch and lab options resolution (luim-advisor-and-course-creation, task 2.2).

For any ``GenerateRequest`` body in which ``labs``, ``include_labs`` and ``lab_options``
are each either absent or valid:

* the body validates;
* the effective Labs_Flag is ``labs`` when sent, else ``include_labs`` when sent, else true;
* each absent ``lab_options`` key takes its default, true;
* ``program_options()`` stores the ``include_labs`` value the request sent, and the
  resolved ``labs`` and ``lab_options``;
* the stage selection depends only on the effective Labs_Flag and the effective lab
  options, so ``include_labs`` in the run params does not change it.

**Validates: Requirements 11.1, 11.2, 11.3, 11.4, 11.6, 11.7, 11.11**
"""

# Feature: luim-advisor-and-course-creation, Property 1: Lab switch resolution
from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

pytest.importorskip("fastapi", reason="FastAPI (requirements.txt) is required for the course routes")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for the course routes")
pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required for the course routes")

from ddi_ai.api.routers.courses import GenerateRequest  # noqa: E402
from ddi_ai.config.schema import EXECUTE_STAGES  # noqa: E402
from ddi_ai.orchestrator.stages import LAB_STAGES, run_stage_names  # noqa: E402

# None means the key is absent from the body.
_OPTIONAL_BOOL = st.one_of(st.none(), st.booleans())
_OPTIONAL_LAB_OPTIONS = st.one_of(
    st.none(),
    st.fixed_dictionaries(
        {},
        optional={"sandboxes": st.booleans(), "demos": st.booleans()},
    ),
)


@st.composite
def lab_cases(draw: st.DrawFn) -> tuple[dict[str, Any], bool | None, bool | None, dict[str, bool] | None]:
    """A valid generate body with ``labs``, ``include_labs`` and ``lab_options`` each absent or valid."""
    labs = draw(_OPTIONAL_BOOL)
    include_labs = draw(_OPTIONAL_BOOL)
    lab_options = draw(_OPTIONAL_LAB_OPTIONS)
    body: dict[str, Any] = {"program": "Introduction to Data Structures"}
    if labs is not None:
        body["labs"] = labs
    if include_labs is not None:
        body["include_labs"] = include_labs
    if lab_options is not None:
        body["lab_options"] = lab_options
    return body, labs, include_labs, lab_options


def _expected_flag(labs: bool | None, include_labs: bool | None) -> bool:
    """Requirements 11.3 and 11.4: ``labs`` wins, then ``include_labs``, then true."""
    if labs is not None:
        return labs
    if include_labs is not None:
        return include_labs
    return True


def _expected_options(lab_options: dict[str, bool] | None) -> dict[str, bool]:
    """Requirement 11.7: each absent key defaults to true."""
    sent = lab_options or {}
    return {"sandboxes": sent.get("sandboxes", True), "demos": sent.get("demos", True)}


# Feature: luim-advisor-and-course-creation, Property 1: Lab switch resolution
@settings(max_examples=100, deadline=None)
@given(case=lab_cases())
def test_lab_switch_and_options_resolve_per_request(
    case: tuple[dict[str, Any], bool | None, bool | None, dict[str, bool] | None],
) -> None:
    body, labs, include_labs, lab_options = case

    request = GenerateRequest.model_validate(body)

    flag = _expected_flag(labs, include_labs)
    options = _expected_options(lab_options)
    assert request.labs == flag
    assert request.lab_options.model_dump() == options

    stored = request.program_options()
    assert stored["include_labs"] == (include_labs if include_labs is not None else True)
    assert stored["labs"] == flag
    assert stored["lab_options"] == options

    # The stage selection reads only the effective flag and options. Adding the stored
    # include_labs value (or any other request-only key) to the params changes nothing.
    configured = list(EXECUTE_STAGES)
    selected = run_stage_names(configured, stored)
    resolved_only = run_stage_names(configured, {"labs": flag, "lab_options": options})
    assert selected == resolved_only
    if not flag:
        assert not set(LAB_STAGES) & set(selected)
