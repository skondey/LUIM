"""Property test for configuration range validation (Property 1).

A pacing, visuals, demo, retention or revise-attempts setting gets a random
candidate value (inside / outside / on the bounds, fractional for whole-number
settings, numeric text, non-numeric text, bools, None, NaN / infinity, lists)
and is loaded through ``load_config``. The permitted ranges below are taken from
the requirements, and the expected outcome is computed here, independently of
``ddi_ai.config.schema.bounded``.

A rejected value raises ``ConfigError`` from ``load_config``: no config object
exists, so no narration, script or render step can start with it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import reduce

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.config.loader import ConfigError, deep_merge, load_config

HOLD_RULE = "(a demo hold may not exceed visuals.max_static_interval_s)"
AFTER_MODEL = "after_model_built"


@dataclass(frozen=True)
class Setting:
    path: tuple[str, ...]
    lo: float
    hi: float
    unit: str = ""
    integer: bool = False
    optional: bool = False  # None = unset (preset / no value)
    lo_exclusive: bool = False
    hold: bool = False  # video.demo hold: must also fit visuals.max_static_interval_s (Req 29.11)
    raw_voice: bool = False  # also accepts "after_model_built"

    @property
    def name(self) -> str:
        return ".".join(self.path)


def _pacing(key: str, lo: float, hi: float, unit: str = "", **kw) -> Setting:
    return Setting(("pacing", "overrides", *key.split(".")), lo, hi, unit, optional=True, **kw)


def _hours(key: str, **kw) -> Setting:
    return Setting(("retention", key), 1, 87600, " h", integer=True, **kw)


SETTINGS = (
    # Req 1.2, 1.3, 1.4, 1.6, 1.8
    _pacing("speaking_rate_wpm", 90, 180, " wpm", integer=True),
    _pacing("elevenlabs_speed", 0.70, 1.20),
    _pacing("elevenlabs_stability", 0.0, 1.0),
    _pacing("piper_length_scale", 0.50, 2.00),
    _pacing("piper_sentence_silence", 0.0, 3.0, " s"),
    _pacing("rate_tolerance_pct", 1, 30, "%"),
    # Req 2.1, 2.3, 2.6
    _pacing("sentence_pause_s", 0.0, 2.0, " s"),
    _pacing("section_pause_s", 0.0, 5.0, " s"),
    _pacing("min_slide_dwell_s", 1, 15, " s"),
    _pacing("reading_s_per_word", 0.0, 1.0, " s"),
    # Req 2.5: video.demo typing / hold values per Pace_Profile (video.demo ranges)
    _pacing("demo.typing_cps", 0, 200, lo_exclusive=True),
    _pacing("demo.pause_before_command_s", 0, 10, " s", hold=True),
    _pacing("demo.pause_after_command_s", 0, 10, " s", hold=True),
    _pacing("demo.pause_after_output_s", 0, 30, " s", hold=True),
    _pacing("demo.pause_per_output_line_s", 0, 1, " s"),
    _pacing("demo.max_pause_after_output_s", 0, 60, " s", hold=True),
    # Req 29.1, 29.5, 29.11, 31.15, 32.14
    Setting(("visuals", "max_sentences_per_beat"), 1, 5, integer=True),
    Setting(("visuals", "max_static_interval_s"), 2, 20, " s"),
    Setting(("visuals", "caption_safe_area_pct"), 10, 25, "%"),
    Setting(("visuals", "max_revise_attempts"), 0, 5, integer=True),
    # Req 30.1, 30.6, 30.11
    Setting(("video", "demo_ratio_target"), 0.0, 0.95),
    Setting(("video", "demo_step_timeout_s"), 5, 600, " s"),
    # Req 22.1: whole hours 1..87600
    _hours("unverified_accounts"),
    _hours("assistant_conversations"),
    _hours("ratelimit_ip"),
    _hours("audit_log"),
    _hours("financial_records", optional=True),
    _hours("raw_voice_uploads", raw_voice=True),
)

# video.demo hold keys and their own field maxima (Req 29.11, bugfix.md 2.14).
DEMO_HOLDS = {
    "pause_before_command_s": 10.0,
    "pause_after_command_s": 10.0,
    "pause_after_output_s": 30.0,
    "max_pause_after_output_s": 60.0,
}

# Single-setting test: the widest static interval, and video.demo holds that fit the
# narrowest one, so only the setting under test can make the load fail.
STATIC_LIMIT = 20.0
BASELINE = {
    "visuals": {"max_static_interval_s": STATIC_LIMIT},
    "video": {"demo": {key: 1.0 for key in DEMO_HOLDS}},
}


# ------------------------------------------------------------------ model


def _number(value: object) -> float | None:
    """The finite number a config value denotes, or None (bools and non-numeric text are not numbers)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _in_range(spec: Setting, number: float) -> bool:
    above = number > spec.lo if spec.lo_exclusive else number >= spec.lo
    return above and number <= spec.hi and (not spec.integer or number.is_integer())


def _range_message(spec: Setting) -> str:
    kind = "a whole number" if spec.integer else "a number"
    u = spec.unit
    if spec.lo_exclusive:
        bounds = f"greater than {spec.lo:g}{u} and at most {spec.hi:g}{u}"
    else:
        bounds = f"from {spec.lo:g}{u} to {spec.hi:g}{u} inclusive"
    if spec.raw_voice:
        return f"{spec.name} must be {AFTER_MODEL} or {kind} {bounds}"
    return f"{spec.name} must be {kind} {bounds}"


def _hold_message(name: str, limit: float, field_max: float) -> str:
    return f"{name} must be a number from 0 s to {min(limit, field_max):g} s inclusive {HOLD_RULE}"


def _nested(path: tuple[str, ...], value: object) -> dict:
    return reduce(lambda inner, key: {key: inner}, reversed(path), value)  # type: ignore[arg-type]


def _get(config: object, path: tuple[str, ...]) -> object:
    return reduce(getattr, path, config)


# ------------------------------------------------------------- strategies

FINITE = {"allow_nan": False, "allow_infinity": False}
# No digits and none of the letters of "nan" / "inf" / "infinity" / exponents: never numeric.
NON_NUMERIC = st.text("xyzqwkpgh -_", max_size=8)


def _numbers(spec: Setting) -> st.SearchStrategy[float | int]:
    lo, hi = spec.lo, spec.hi
    edges = [lo, hi, math.nextafter(lo, -math.inf), math.nextafter(hi, math.inf)]
    return st.one_of(
        st.floats(lo, hi),  # inside (lo itself is outside when lo_exclusive)
        st.floats(-1e9, 1e9, **FINITE),  # mostly outside
        st.integers(math.floor(lo) - 3, math.ceil(hi) + 3),
        st.integers(math.floor(lo) - 3, math.ceil(hi) + 3).map(float),  # whole-number floats
        st.sampled_from(edges),
    )


@st.composite
def candidates(draw):
    spec = draw(st.sampled_from(SETTINGS))
    numbers = _numbers(spec)
    options = [
        numbers,
        numbers.map(lambda n: f" {n!r} "),  # numeric text (e.g. from an env override)
        st.booleans(),
        st.none(),
        st.sampled_from([math.nan, math.inf, -math.inf, "nan", "inf", "-Infinity"]),
        NON_NUMERIC,
        st.lists(st.integers(0, 5), max_size=2),
    ]
    if spec.raw_voice:
        options.append(st.just(AFTER_MODEL))
    return spec, draw(st.one_of(options))


@st.composite
def hold_scenarios(draw):
    limit = draw(st.floats(2, 20))

    def hold(field_max: float) -> float:
        fits = min(limit, field_max)
        return draw(st.one_of(st.floats(0, fits), st.floats(0, field_max), st.just(fits)))

    video = {key: hold(field_max) for key, field_max in DEMO_HOLDS.items()}
    pacing = {key: draw(st.none()) if draw(st.booleans()) else hold(mx) for key, mx in DEMO_HOLDS.items()}
    return limit, video, pacing


# ------------------------------------------------------------------ tests


# Feature: paid-access-security-and-assistant, Property 1: Configuration range validation
@settings(max_examples=200, deadline=None)
@given(candidates())
def test_setting_accepted_iff_inside_permitted_range(candidate):
    """**Validates: Requirements 1.2, 1.8, 2.6, 22.1, 29.11, 30.11, 32.14**"""
    spec, value = candidate
    overrides = deep_merge(BASELINE, _nested(spec.path, value))

    number = _number(value)
    if value is None:
        accepted, expected_value = spec.optional, None
    elif spec.raw_voice and value == AFTER_MODEL:
        accepted, expected_value = True, AFTER_MODEL
    else:
        accepted = number is not None and _in_range(spec, number)
        expected_value = (int(number) if spec.integer else number) if accepted else None
    exceeds_hold = accepted and spec.hold and number is not None and number > STATIC_LIMIT

    if accepted and not exceeds_hold:
        loaded = _get(load_config("test", env={}, overrides=overrides), spec.path)
        assert loaded == expected_value
        if expected_value is not None and expected_value != AFTER_MODEL:
            assert type(loaded) is (int if spec.integer else float)
        return

    try:
        load_config("test", env={}, overrides=overrides)
    except ConfigError as exc:
        message = str(exc)
    else:
        raise AssertionError(f"{spec.name}={value!r} was accepted")
    # The error names the setting and its permitted range.
    if exceeds_hold:
        assert _hold_message(spec.name, STATIC_LIMIT, spec.hi) in message
    else:
        assert _range_message(spec) in message


# Feature: paid-access-security-and-assistant, Property 1: Configuration range validation
@settings(max_examples=100, deadline=None)
@given(hold_scenarios())
def test_demo_holds_must_fit_max_static_interval(scenario):
    """**Validates: Requirements 29.11**"""
    limit, video, pacing = scenario
    overrides = {
        "visuals": {"max_static_interval_s": limit},
        "video": {"demo": video},
        "pacing": {"overrides": {"demo": pacing}},
    }
    holds = {f"video.demo.{k}": (v, DEMO_HOLDS[k]) for k, v in video.items()}
    holds.update({f"pacing.overrides.demo.{k}": (v, DEMO_HOLDS[k]) for k, v in pacing.items()})
    offenders = {name for name, (value, _) in holds.items() if value is not None and value > limit}

    if not offenders:
        cfg = load_config("test", env={}, overrides=overrides)
        assert cfg.visuals.max_static_interval_s == limit
        for key, value in video.items():
            assert getattr(cfg.video.demo, key) == value
        for key, value in pacing.items():
            assert getattr(cfg.pacing.overrides.demo, key) == value
        return

    try:
        load_config("test", env={}, overrides=overrides)
    except ConfigError as exc:
        message = str(exc)
    else:
        raise AssertionError(f"holds {sorted(offenders)} exceed {limit} s but were accepted")
    for name, (_, field_max) in holds.items():
        if name in offenders:
            assert _hold_message(name, limit, field_max) in message
        else:
            assert f"{name} must" not in message
