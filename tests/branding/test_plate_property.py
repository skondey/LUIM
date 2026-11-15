"""Task 2.2: Property 56, Logo plate decision, Python side (design Part C, Correctness Properties).

- Property 56 runs over generated representative colours, surfaces (including ones close to the
  representative colour, so plates are needed often), Theme_Tokens and candidate lists.
- ``scripts/gen_contrast_vectors.py`` writes ``logo_plate`` cases into
  ``tests/fixtures/branding/contrast_vectors.json``. The example tests check that the generator's
  cases cover all three branches of the rule and that every committed case matches
  ``logo_plate``. vitest asserts the same cases against ``frontend/src/branding/plate.ts``
  (task 7.6), which is the TypeScript side of Property 56.

The renderer half of Property 56 (``pick_full_logo`` sets ``needs_plate`` by the same 3:1
comparison) is tested with ``pick_full_logo`` in task 9.2.

**Validates: Requirements 26.8, 27.6**
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.branding.contrast import normalise, ratio
from ddi_ai.branding.fields import THEME_TOKENS
from ddi_ai.branding.plate import BLACK, WHITE, logo_plate, logo_plate_for, plate_candidates

REPO = Path(__file__).resolve().parents[2]
DEFAULT_FILE = REPO / "config" / "branding" / "default.json"
SCRIPT = REPO / "scripts" / "gen_contrast_vectors.py"
VECTORS_FILE = REPO / "tests" / "fixtures" / "branding" / "contrast_vectors.json"
SRGB_FILE = REPO / "config" / "branding" / "srgb_linear.json"

NOT_GENERATED = (
    "{name} is not committed yet; the operator writes it at checkpoint 6 with "
    r"'.\.venv\Scripts\python.exe scripts\gen_contrast_vectors.py'"
)

PLATE_MIN = 3.0  # WCAG non-text minimum, written out here rather than read from the module


def _hex(value: int, upper: bool) -> str:
    text = f"#{value:06x}"
    return text.upper() if upper else text


# "#rrggbb" in either letter case.
colours = st.builds(_hex, st.integers(min_value=0, max_value=0xFFFFFF), st.booleans())
token_sets = st.fixed_dictionaries({name: colours for name in THEME_TOKENS})


def _nudge(colour: str, deltas: tuple[int, int, int]) -> str:
    rgb = [int(colour[i : i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{min(255, max(0, v + d)):02x}" for v, d in zip(rgb, deltas))


@st.composite
def rep_and_surface(draw: st.DrawFn) -> tuple[str, str]:
    """A representative colour and a surface: random, identical, or a small step away."""
    rep = draw(colours)
    surface = draw(
        st.one_of(
            colours,
            st.just(rep),
            st.tuples(*([st.integers(min_value=-24, max_value=24)] * 3)).map(lambda d: _nudge(rep, d)),
        )
    )
    return rep, surface


def _swapcase_tokens(tokens: dict[str, str]) -> dict[str, str]:
    return {name: value.swapcase() for name, value in tokens.items()}


# Feature: luim-rebrand-and-custom-branding, Property 56: Logo plate decision
@settings(max_examples=100, deadline=None)
@given(pair=rep_and_surface(), tokens=token_sets, candidates=st.lists(colours, max_size=5))
def test_property_56_logo_plate_decision(
    pair: tuple[str, str], tokens: dict[str, str], candidates: list[str]
) -> None:
    """**Validates: Requirements 26.8, 27.6**"""
    rep, surface = pair
    needs_plate = ratio(rep, surface) < PLATE_MIN

    # The branding's Theme_Tokens give the candidates [text, background, #ffffff, #000000].
    token_candidates = [normalise(tokens["text"]), normalise(tokens["background"]), WHITE, BLACK]
    assert plate_candidates(tokens) == token_candidates
    result = logo_plate_for(rep, surface, tokens)
    assert result == logo_plate(rep, surface, token_candidates)
    if needs_plate:
        # White or black always reaches 3:1 against any colour, so a token list never falls back.
        assert max(ratio(WHITE, rep), ratio(BLACK, rep)) >= PLATE_MIN
        assert result == next(c for c in token_candidates if ratio(c, rep) >= PLATE_MIN)
    else:
        assert result is None

    # Any candidate list: the first one reaching 3:1, else the better of white and black.
    any_result = logo_plate(rep, surface, candidates)
    if needs_plate:
        passing = [normalise(c) for c in candidates if ratio(c, rep) >= PLATE_MIN]
        fallback = WHITE if ratio(WHITE, rep) >= ratio(BLACK, rep) else BLACK
        assert any_result == (passing[0] if passing else fallback)
        assert any_result is not None
        assert ratio(any_result, rep) >= PLATE_MIN  # a plate always makes the Logo visible
        assert any_result == normalise(any_result)  # lower-case "#rrggbb"
    else:
        assert any_result is None

    # Letter case never changes the decision.
    assert logo_plate_for(rep.swapcase(), surface.swapcase(), _swapcase_tokens(tokens)) == result
    assert logo_plate(rep.swapcase(), surface.swapcase(), [c.swapcase() for c in candidates]) == any_result


# --------------------------------------------------------------------------- #
# Shared vectors (Python side; vitest asserts the same cases for plate.ts)
# --------------------------------------------------------------------------- #


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gen_contrast_vectors", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _plate_cases_ok(cases: list[dict[str, Any]]) -> None:
    for v in cases:
        assert set(v) == {"rep", "surface", "candidates", "result"}, v
        assert logo_plate(v["rep"], v["surface"], v["candidates"]) == v["result"], v


def test_generator_plate_cases_cover_every_branch() -> None:
    gen = _load_script()
    default_fields = json.loads(DEFAULT_FILE.read_text("utf-8"))["fields"]
    cases = gen.build_vectors(default_fields)["logo_plate"]
    assert len(cases) == len(gen.FIXED_PLATE) + gen.RANDOM_PLATE
    _plate_cases_ok(cases)

    no_plate = [v for v in cases if v["result"] is None]
    from_candidate = [
        v for v in cases if v["result"] is not None and v["result"] in [normalise(c) for c in v["candidates"]]
    ]
    fallback = [
        v
        for v in cases
        if v["result"] is not None and not any(ratio(c, v["rep"]) >= PLATE_MIN for c in v["candidates"])
    ]
    assert no_plate and from_candidate and fallback
    # The fixed cases come first, in order, with the documented results.
    assert [v["result"] for v in cases[: len(gen.FIXED_PLATE)]] == [None, "#f6f3ed", WHITE, BLACK, WHITE]


def test_every_committed_logo_plate_vector() -> None:
    for path in (SRGB_FILE, VECTORS_FILE):
        if not path.is_file():
            pytest.skip(NOT_GENERATED.format(name=path.relative_to(REPO).as_posix()))
    vectors = json.loads(VECTORS_FILE.read_text("utf-8"))
    cases = vectors.get("logo_plate")
    assert cases, (
        "contrast_vectors.json has no logo_plate cases; regenerate it with "
        r"'.\.venv\Scripts\python.exe scripts\gen_contrast_vectors.py'"
    )
    _plate_cases_ok(cases)
