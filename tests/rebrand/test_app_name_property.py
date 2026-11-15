"""app.name validation and derived User-Agents: Property 41 and its example cases (Requirements 1.4, 4.4, 4.8, 4.9)."""

from __future__ import annotations

import unicodedata

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from ddi_ai.accounts.breach import auth_user_agent
from ddi_ai.config.loader import ConfigError, load_config
from ddi_ai.config.schema import APP_NAME_MAX_CHARS, DEFAULT_APP_NAME, AppSection
from ddi_ai.research.search import research_user_agent


def _has_control_characters(text: str) -> bool:
    return any(ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in text)


def _accepted_name(candidate: str) -> str | None:
    """The app.name the Platform must load, or None when it must refuse (Req 1.4, 4.9)."""
    text = unicodedata.normalize("NFC", candidate.strip())
    if 1 <= len(text) <= APP_NAME_MAX_CHARS and not _has_control_characters(text):
        return text
    return None


# Candidates around the rules: ordinary text, lengths near 40, spaces and control characters.
candidates = st.one_of(
    st.text(max_size=60),
    st.text(alphabet=st.characters(exclude_categories=("Cs",)), min_size=35, max_size=50),
    st.from_regex(r"[A-Za-z ]{0,45}", fullmatch=True),
    st.text(alphabet=st.sampled_from(["\x00", "\x1f", "\x7f", "\x85", "\x9f", " ", "A", "\u00e9"]), max_size=20),
)
valid_names = candidates.map(_accepted_name).filter(lambda name: name is not None)
contacts = st.one_of(st.none(), st.sampled_from(["https://learn.example.org", "ops@example.org"]))


# Feature: luim-rebrand-and-custom-branding, Property 41: app.name validation and derived User-Agents
@settings(max_examples=100)
@given(candidate=candidates)
def test_property_41_app_name_is_accepted_only_when_valid(candidate: str) -> None:
    """**Validates: Requirements 1.4, 4.9**"""
    expected = _accepted_name(candidate)
    if expected is None:
        with pytest.raises(ValidationError, match="app.name"):
            AppSection(name=candidate)
    else:
        assert AppSection(name=candidate).name == expected


# Feature: luim-rebrand-and-custom-branding, Property 41: app.name validation and derived User-Agents
@settings(max_examples=100)
@given(candidate=candidates)
def test_property_41_configuration_loads_if_and_only_if_app_name_is_valid(candidate: str) -> None:
    """**Validates: Requirements 1.4, 4.9**"""
    expected = _accepted_name(candidate)
    overrides = {"app": {"name": candidate}}
    if expected is None:
        with pytest.raises(ConfigError, match="app.name"):
            load_config("test", env={}, overrides=overrides)
    else:
        assert load_config("test", env={}, overrides=overrides).app.name == expected


# Feature: luim-rebrand-and-custom-branding, Property 41: app.name validation and derived User-Agents
@settings(max_examples=100)
@given(name=valid_names, contact=contacts)
def test_property_41_user_agents_begin_with_the_name_and_hyphenated_spaces(name: str, contact: str | None) -> None:
    """**Validates: Requirements 4.4, 4.8**"""
    configured = AppSection(name=name).name
    prefix = configured.replace(" ", "-")
    assert auth_user_agent(configured).startswith(prefix)
    assert research_user_agent(configured, contact).startswith(prefix)
    assert " " not in auth_user_agent(configured)
    assert " " not in research_user_agent(configured, contact).split("/", 1)[0]


# --------------------------------------------------------------------------- example cases


def test_default_app_name_is_luim_in_schema_and_user_agents() -> None:
    assert DEFAULT_APP_NAME == "LUIM"
    assert AppSection().name == "LUIM"
    assert auth_user_agent(DEFAULT_APP_NAME) == "LUIM-Auth-Service"


def test_user_agents_follow_a_configured_name_with_spaces() -> None:
    configured = load_config("test", env={}, overrides={"app": {"name": "Acme Learn"}}).app.name
    assert auth_user_agent(configured) == "Acme-Learn-Auth-Service"
    assert research_user_agent(configured, "https://learn.example.org").startswith("Acme-Learn/")


@pytest.mark.parametrize("name", ["", "   ", "x" * 41, "Acme\nLearn", "Acme\x7fLearn"])
def test_invalid_app_name_refuses_to_load_and_names_the_setting(name: str) -> None:
    with pytest.raises(ConfigError, match="app.name"):
        load_config("test", env={}, overrides={"app": {"name": name}})
