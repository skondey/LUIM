"""Env name canonicalisation: Property 48 (Requirements 32.10, 34.5, 34.6, 34.7, 34.8).

The rules are stated in design I.1 and implemented in ``ddi_ai/config/env_names.py``. The
helpers in this module restate the rules from the design and do not call the code under test.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import ddi_ai.config.env_names as env_names
from ddi_ai.config.env_names import canonicalise, log_notices, luim_name, read

DDI = "DDI_"
LUIM = "LUIM_"
# Variables outside the rename. They must pass through canonicalise unchanged.
UNRELATED = ("PATH_HINT", "HOME_DIR_OVERRIDE")

# Values use lower-case letters and digits only, with no whitespace. Names are upper-case, and
# the notice wording has no run of four characters from this set, so a notice that echoes a
# value fails the substring check. Within this set the values are otherwise arbitrary.
VALUE_ALPHABET = "0123456789xzqjkvw"

KNOWN_SUFFIXES = (
    "DATA_KEK",
    "SIGNING_KEY",
    "WEBHOOK_SECRET",
    "INDEX_KEY",
    "CONFIG_DIR",
    "PROFILE",
    "DEFAULT_PROFILE",
    "API_KEYS",
    "API_KEY_REQUIRED",
    "RATE_LIMIT_PER_MINUTE",
    "GEOIP_CITY_DB",
    "PACING__PRESET",
    "VIDEO__DEMO__HOLD",
)

suffixes = st.one_of(
    st.sampled_from(KNOWN_SUFFIXES),
    st.from_regex(r"[A-Z][A-Z_]{0,15}", fullmatch=True),
)
values = st.one_of(
    st.sampled_from(["", " ", "\t", " \n "]),
    st.text(alphabet=VALUE_ALPHABET, min_size=1, max_size=12),
)


@st.composite
def environments(draw: st.DrawFn) -> tuple[dict[str, str], tuple[str, ...]]:
    """An environment with any mix of LUIM_, DDI_ and unset names, and the suffixes it uses."""
    chosen = tuple(draw(st.lists(suffixes, min_size=1, max_size=6, unique=True)))
    env: dict[str, str] = {}
    for suffix in chosen:
        if draw(st.booleans()):
            env[LUIM + suffix] = draw(values)
        if draw(st.booleans()):
            env[DDI + suffix] = draw(values)
    for name in UNRELATED:
        if draw(st.booleans()):
            env[name] = draw(values)
    return env, chosen


def _is_set(value: str | None) -> bool:
    """A name counts as set when its value is present and not blank (design I.1)."""
    return value is not None and value.strip() != ""


def _expected(env: Mapping[str, str], suffix: str) -> tuple[str | None, str | None]:
    """The value used under the LUIM name, and the notice kind (None when there is no notice)."""
    current = env.get(LUIM + suffix)
    legacy = env.get(DDI + suffix)
    if _is_set(current):
        return current, ("ignored" if _is_set(legacy) else None)
    if _is_set(legacy):
        return legacy, "deprecated"
    return None, None


def _resolved(values_by_name: Mapping[str, str]) -> dict[str, str]:
    """The LUIM names that resolve to a value, plus the unrelated variables."""
    return {
        key: value
        for key, value in values_by_name.items()
        if (key.startswith(LUIM) and _is_set(value)) or key in UNRELATED
    }


def _echoes_a_value(text: str, env: Mapping[str, str]) -> bool:
    """True when ``text`` contains four consecutive characters of any value in ``env``."""
    return any(value[i : i + 4] in text for value in env.values() for i in range(len(value) - 3))


def _rename_unset_ddi_names(env: Mapping[str, str], chosen: tuple[str, ...]) -> dict[str, str]:
    """Move each set DDI_ value to its LUIM name, for names whose LUIM name is not set."""
    renamed = dict(env)
    for suffix in chosen:
        legacy, current = DDI + suffix, LUIM + suffix
        if _is_set(env.get(legacy)) and not _is_set(env.get(current)):
            renamed.pop(legacy)
            renamed[current] = env[legacy]
    return renamed


class _Sink(logging.Handler):
    """Keeps the text of every record it receives."""

    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@pytest.fixture(autouse=True)
def _fresh_notice_log() -> Iterator[None]:
    """``log_notices`` keeps a process-wide set. Each test starts and ends with it empty."""
    env_names._logged.clear()
    yield
    env_names._logged.clear()


# Feature: luim-rebrand-and-custom-branding, Property 48: Env name canonicalisation
@settings(max_examples=100, deadline=None)
@given(data=environments())
def test_property_48_canonicalise_applies_luim_wins_and_the_blank_rules(
    data: tuple[dict[str, str], tuple[str, ...]],
) -> None:
    """**Validates: Requirements 32.10, 34.5, 34.6, 34.7, 34.8**"""
    env, chosen = data
    canonical, notices = canonicalise(env)

    assert not any(key.startswith(DDI) for key in canonical)
    for suffix in chosen:
        value, _ = _expected(env, suffix)
        if value is None:
            assert not _is_set(canonical.get(LUIM + suffix))
        else:
            assert canonical[LUIM + suffix] == value
    for name in UNRELATED:
        if name in env:
            assert canonical[name] == env[name]

    expected_notices = []
    for suffix in chosen:
        _, kind = _expected(env, suffix)
        if kind is not None:
            expected_notices.append((kind, DDI + suffix, LUIM + suffix))
    assert sorted((n.kind, n.legacy, n.current) for n in notices) == sorted(expected_notices)

    # Canonical output has no DDI_ names left, so a second pass changes nothing.
    again, again_notices = canonicalise(canonical)
    assert again == canonical
    assert again_notices == ()


# Feature: luim-rebrand-and-custom-branding, Property 48: Env name canonicalisation
@settings(max_examples=100, deadline=None)
@given(data=environments())
def test_property_48_notices_name_variables_and_never_echo_values(
    data: tuple[dict[str, str], tuple[str, ...]],
) -> None:
    """**Validates: Requirements 34.6, 34.7**"""
    env, _ = data
    _, notices = canonicalise(env)
    for notice in notices:
        message = notice.message()
        assert notice.legacy in message
        assert notice.current in message
        assert not _echoes_a_value(message, env)


# Feature: luim-rebrand-and-custom-branding, Property 48: Env name canonicalisation
@settings(max_examples=100, deadline=None)
@given(data=environments())
def test_property_48_renaming_ddi_names_keeps_the_resolved_values(
    data: tuple[dict[str, str], tuple[str, ...]],
) -> None:
    """**Validates: Requirements 32.10, 34.5, 34.8**"""
    env, chosen = data
    original, _ = canonicalise(env)
    renamed, _ = canonicalise(_rename_unset_ddi_names(env, chosen))
    assert _resolved(renamed) == _resolved(original)


# Feature: luim-rebrand-and-custom-branding, Property 48: Env name canonicalisation
@settings(max_examples=100, deadline=None)
@given(data=environments(), extra=values)
def test_property_48_adding_a_ddi_name_under_a_set_luim_name_changes_nothing(
    data: tuple[dict[str, str], tuple[str, ...]], extra: str
) -> None:
    """**Validates: Requirements 34.6, 34.8**"""
    env, chosen = data
    base, _ = canonicalise(env)
    for suffix in chosen:
        if not _is_set(env.get(LUIM + suffix)):
            continue
        extended = {**env, DDI + suffix: extra}
        canonical, notices = canonicalise(extended)
        assert _resolved(canonical) == _resolved(base)
        ignored = {(n.kind, n.legacy, n.current) for n in notices}
        assert (("ignored", DDI + suffix, LUIM + suffix) in ignored) is _is_set(extra)


# Feature: luim-rebrand-and-custom-branding, Property 48: Env name canonicalisation
@settings(max_examples=100, deadline=None)
@given(data=environments())
def test_property_48_read_returns_the_luim_value_or_the_ddi_fallback(
    data: tuple[dict[str, str], tuple[str, ...]],
) -> None:
    """**Validates: Requirements 34.5, 34.6, 34.8**"""
    env, chosen = data
    canonical, _ = canonicalise(env)
    for suffix in chosen:
        expected, _ = _expected(env, suffix)
        assert read(env, suffix) == expected
        resolved = canonical.get(LUIM + suffix)
        assert read(env, suffix) == (resolved if _is_set(resolved) else None)


# Feature: luim-rebrand-and-custom-branding, Property 48: Env name canonicalisation
@settings(max_examples=100, deadline=None)
@given(suffix=suffixes)
def test_property_48_luim_name_maps_ddi_names_and_nothing_else(suffix: str) -> None:
    """**Validates: Requirements 32.10, 34.5**"""
    assert luim_name(DDI + suffix) == LUIM + suffix
    assert luim_name((DDI + suffix).lower()) == LUIM + suffix
    assert luim_name(LUIM + suffix) is None
    assert luim_name(DDI) is None


# Feature: luim-rebrand-and-custom-branding, Property 48: Env name canonicalisation
@settings(max_examples=100, deadline=None)
@given(data=environments())
def test_property_48_notices_are_logged_once_per_process_and_name_variables_only(
    data: tuple[dict[str, str], tuple[str, ...]],
) -> None:
    """**Validates: Requirements 34.6, 34.7**"""
    env, _ = data
    _, notices = canonicalise(env)
    sink = _Sink()
    logger = logging.Logger("tests.rename.env_notices", level=logging.DEBUG)
    logger.addHandler(sink)

    env_names._logged.clear()
    log_notices(notices, logger)
    first_pass = list(sink.messages)
    log_notices(notices, logger)

    assert first_pass == [notice.message() for notice in notices]
    assert sink.messages == first_pass
    assert not any(_echoes_a_value(message, env) for message in first_pass)
