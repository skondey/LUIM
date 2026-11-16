"""Voice clone descriptions: Property 39 and its example cases (Requirements 5.1 to 5.6)."""

from __future__ import annotations

import uuid

import pytest

pytest.importorskip("python_multipart", reason="python-multipart (requirements.txt) is required by the voice routes")

from fastapi import HTTPException  # noqa: E402
from hypothesis import assume, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from luim.api.routers.voice_verification import (  # noqa: E402
    LEGACY_CLONE_PREFIX,
    LUIM_CLONE_PREFIX,
    _check_own_cloned_voice,
    _names_other_profile,
    clone_description,
    parse_clone_description,
)
from luim.voice_engine.providers.elevenlabs import ElevenLabsVoiceInfo  # noqa: E402

PROVIDER_VOICE_ID = "Xq7fA0bC9dE1fG2hI3jK"
PRODUCT_PREFIXES = (LUIM_CLONE_PREFIX, LEGACY_CLONE_PREFIX)

profile_ids = st.uuids(version=4)
# Organisation names with letters and spaces only, so the 409 text cannot contain a legacy literal.
product_names = st.from_regex(r"[A-Za-z][A-Za-z ]{0,30}[A-Za-z]", fullmatch=True)
# Descriptions that start with neither prefix, so the provider voice is not a Platform clone.
other_descriptions = st.text(max_size=120).filter(lambda text: not text.startswith(PRODUCT_PREFIXES))


def _voice(description: str | None, category: str = "cloned") -> ElevenLabsVoiceInfo:
    """Provider lookup result for a voice that the key's own account cloned."""
    return ElevenLabsVoiceInfo(
        voice_id=PROVIDER_VOICE_ID,
        name=None,
        category=category,
        is_owner=True,
        original_voice_id=None,
        description=description,
    )


def _canonical_id(text: str) -> uuid.UUID | None:
    """The id that ``text`` names when it is exactly the canonical lower-case hyphenated form."""
    try:
        parsed = uuid.UUID(text)
    except ValueError:
        return None
    return parsed if str(parsed) == text else None


# Feature: luim-rebrand-and-custom-branding, Property 39: Voice clone descriptions
@settings(max_examples=100)
@given(profile_id=profile_ids)
def test_property_39_new_clones_get_the_luim_prefix_and_canonical_id(profile_id: uuid.UUID) -> None:
    """**Validates: Requirements 5.1, 5.2, 5.3, 5.5, 5.6**"""
    description = clone_description(profile_id)
    assert description == LUIM_CLONE_PREFIX + str(profile_id)
    assert clone_description(str(profile_id).upper()) == description  # canonical form, whatever the input case
    assert parse_clone_description(description) == profile_id


# Feature: luim-rebrand-and-custom-branding, Property 39: Voice clone descriptions
@settings(max_examples=100)
@given(profile_id=profile_ids, other_id=profile_ids, prefix=st.sampled_from(PRODUCT_PREFIXES))
def test_property_39_either_prefix_names_the_id_that_follows_it(
    profile_id: uuid.UUID, other_id: uuid.UUID, prefix: str
) -> None:
    """**Validates: Requirements 5.2, 5.5**"""
    description = prefix + str(profile_id)
    assert parse_clone_description(description) == profile_id
    assert _names_other_profile(description, profile_id) is False
    assert _names_other_profile(description, other_id) == (other_id != profile_id)


# Feature: luim-rebrand-and-custom-branding, Property 39: Voice clone descriptions
@settings(max_examples=100)
@given(
    prefix=st.sampled_from(PRODUCT_PREFIXES),
    rest=st.one_of(
        profile_ids.map(str),
        profile_ids.map(lambda value: str(value).upper()),
        st.text(max_size=40),
    ),
)
def test_property_39_only_a_canonical_id_after_a_prefix_is_read(prefix: str, rest: str) -> None:
    """**Validates: Requirements 5.2**"""
    assert parse_clone_description(prefix + rest) == _canonical_id(rest)


# Feature: luim-rebrand-and-custom-branding, Property 39: Voice clone descriptions
@settings(max_examples=100)
@given(text=other_descriptions, profile_id=profile_ids, product=product_names)
def test_property_39_other_descriptions_are_not_rejected_for_their_description(
    text: str, profile_id: uuid.UUID, product: str
) -> None:
    """**Validates: Requirements 5.6**"""
    assert parse_clone_description(text) is None
    assert _names_other_profile(text, profile_id) is False
    assert _check_own_cloned_voice(_voice(text), PROVIDER_VOICE_ID, profile_id, product) == "cloned"


# Feature: luim-rebrand-and-custom-branding, Property 39: Voice clone descriptions
@settings(max_examples=100)
@given(
    profile_id=profile_ids,
    other_id=profile_ids,
    prefix=st.sampled_from(PRODUCT_PREFIXES),
    product=product_names,
)
def test_property_39_another_profile_is_refused_with_409_naming_the_org(
    profile_id: uuid.UUID, other_id: uuid.UUID, prefix: str, product: str
) -> None:
    """**Validates: Requirements 5.3**"""
    assume(other_id != profile_id)
    with pytest.raises(HTTPException) as err:
        _check_own_cloned_voice(_voice(prefix + str(other_id)), PROVIDER_VOICE_ID, profile_id, product)
    assert err.value.status_code == 409
    assert product in err.value.detail
    assert "DDI-" + "Ai" not in err.value.detail


# Feature: luim-rebrand-and-custom-branding, Property 39: Voice clone descriptions
@settings(max_examples=100)
@given(profile_id=profile_ids, prefix=st.sampled_from(PRODUCT_PREFIXES), product=product_names)
def test_property_39_the_same_profile_passes_the_description_check(
    profile_id: uuid.UUID, prefix: str, product: str
) -> None:
    """**Validates: Requirements 5.5**"""
    description = prefix + str(profile_id)
    assert _names_other_profile(description, profile_id) is False
    assert _check_own_cloned_voice(_voice(description), PROVIDER_VOICE_ID, profile_id, product) == "cloned"


# --------------------------------------------------------------------------- example cases


def test_prefix_texts_are_the_luim_and_legacy_wording() -> None:
    assert LUIM_CLONE_PREFIX == "LUIM voice profile "
    assert LEGACY_CLONE_PREFIX == "DDI-" + "Ai voice profile "


@pytest.mark.parametrize(
    "text",
    ["luim voice profile ", "LUIM voice profile", "lUIM voice profile ", "ddi-ai voice profile ", "DDI-" + "Ai voice profile"],
)
def test_prefix_match_is_case_sensitive_and_keeps_the_trailing_space(text: str) -> None:
    profile_id = uuid.UUID("3f2b9c1e-7a4d-4e8b-9c2a-5d6e7f8a9b0c")
    assert parse_clone_description(text + str(profile_id)) is None
    assert _names_other_profile(text + str(profile_id), uuid.uuid4()) is False


def test_missing_description_is_not_a_platform_clone() -> None:
    assert parse_clone_description(None) is None
    assert _check_own_cloned_voice(_voice(None), PROVIDER_VOICE_ID, uuid.uuid4(), "Acme Learn") == "cloned"


def test_409_message_for_another_profile_is_exact_and_names_the_org() -> None:
    profile_id = uuid.UUID("11111111-2222-4333-8444-555555555555")
    other_id = uuid.UUID("66666666-7777-4888-8999-aaaaaaaaaaaa")
    with pytest.raises(HTTPException) as err:
        _check_own_cloned_voice(_voice(clone_description(other_id)), PROVIDER_VOICE_ID, profile_id, "Acme Learn")
    assert err.value.status_code == 409
    assert err.value.detail == "this ElevenLabs voice was cloned by Acme Learn for another voice profile"
