"""Property test: any non-blank Discipline is accepted (luim-advisor-and-course-creation, task 2.3).

For any non-blank string of up to 200 code points used as the ``program`` field, a
``GenerateRequest`` with every other field at its default validates and keeps the program
text unchanged. The topic is never checked against a fixed list.

``GenerateRequest.program`` does not strip whitespace itself. The generate route trims it
later in ``normalize_program_name``. So the generated text has no leading or trailing
whitespace, and the model must return it exactly. Characters are limited to text that the
model takes as a string: no lone surrogates, which cannot be encoded as UTF-8, and no
control characters, which the route rejects.

**Validates: Requirements 5.1**
"""

# Feature: luim-advisor-and-course-creation, Property 4: Any non-blank Discipline is accepted
from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

pytest.importorskip("fastapi", reason="FastAPI (requirements.txt) is required for the course routes")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for the course routes")
pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required for the course routes")

from ddi_ai.api.routers.courses import GenerateRequest  # noqa: E402

MAX_DISCIPLINE_CODE_POINTS = 200

# Text the model takes as a string: no lone surrogates (not UTF-8 encodable), no control characters.
_TEXT_CHARACTERS = st.characters(blacklist_categories=("Cs", "Cc"))


def _is_non_blank_and_trimmed(text: str) -> bool:
    """Non-empty, and equal to its own trimmed form, so it is non-blank and has no outer whitespace."""
    return text != "" and text == text.strip()


# Non-blank text, 1 to 200 code points, with no leading or trailing whitespace.
disciplines = st.text(
    alphabet=_TEXT_CHARACTERS,
    min_size=1,
    max_size=MAX_DISCIPLINE_CODE_POINTS,
).filter(_is_non_blank_and_trimmed)


# Feature: luim-advisor-and-course-creation, Property 4: Any non-blank Discipline is accepted
@settings(max_examples=100, deadline=None)
@given(program=disciplines)
def test_any_non_blank_discipline_is_accepted_unchanged(program: str) -> None:
    assert 1 <= len(program) <= MAX_DISCIPLINE_CODE_POINTS

    request = GenerateRequest.model_validate({"program": program})

    assert request.program == program
