"""Property test for envelope encryption (Req 16.3, 16.9).

For random plaintexts, associated data and KEKs: encrypt/decrypt round-trips,
the ciphertext never contains a plaintext of 8+ bytes, and decryption under a
different key, different AAD or with any single modified byte raises
``DecryptionError`` carrying no data.

Example-based checks (blob layout, wrapped DEKs, missing keys) live in
tests/unit/test_crypto.py.
"""

from __future__ import annotations

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from ddi_ai.security.crypto import DecryptionError, Envelope, aad

CATEGORY = "email"

keks = st.binary(min_size=32, max_size=64)
plaintexts = st.one_of(st.binary(max_size=512), st.text(max_size=128))
identifiers = st.text("abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=20)
row_ids = st.one_of(st.integers(min_value=0, max_value=2**63 - 1), st.uuids().map(str))
associated = st.one_of(
    st.builds(aad, identifiers, identifiers, row_ids),  # the production table.column.row_id form
    st.binary(max_size=64),
)


def _envelope(kek: bytes) -> Envelope:
    env = Envelope(kek)
    env.create_data_key(CATEGORY)
    return env


def _assert_fails_without_data(env: Envelope, blob: bytes, associated_data: bytes) -> None:
    # Fixed message and no chained exception: nothing about plaintext, key or ciphertext leaks.
    with pytest.raises(DecryptionError) as exc:
        env.decrypt(CATEGORY, blob, associated_data)
    assert str(exc.value) == "decryption failed"
    assert exc.value.__cause__ is None and exc.value.__context__ is None


# Feature: paid-access-security-and-assistant, Property 57: Envelope encryption round trip
@settings(max_examples=100, deadline=None)
@given(
    kek=keks,
    other_kek=keks,
    plaintext=plaintexts,
    associated_data=associated,
    other_associated=associated,
    data=st.data(),
)
def test_envelope_encryption_round_trip_property(kek, other_kek, plaintext, associated_data, other_associated, data):
    """**Validates: Requirements 16.3, 16.9**"""
    assume(kek != other_kek)
    assume(other_associated != associated_data)
    expected = plaintext.encode("utf-8") if isinstance(plaintext, str) else plaintext

    env = _envelope(kek)
    blob = env.encrypt(CATEGORY, plaintext, associated_data)

    # Round trip, also after reloading the wrapped DEK under the same KEK.
    assert env.decrypt(CATEGORY, blob, associated_data) == expected
    assert Envelope(kek, env.wrapped_keys()).decrypt(CATEGORY, blob, associated_data) == expected
    if isinstance(plaintext, str):
        assert env.decrypt_text(CATEGORY, blob, associated_data) == plaintext

    # Ciphertext does not reveal the plaintext.
    if len(expected) >= 8:
        assert expected not in blob

    # Different key: another KEK (hence another DEK) fails, and so does a fresh DEK under the same KEK.
    _assert_fails_without_data(_envelope(other_kek), blob, associated_data)
    _assert_fails_without_data(_envelope(kek), blob, associated_data)

    # Different AAD fails.
    _assert_fails_without_data(env, blob, other_associated)

    # Any modified byte fails.
    index = data.draw(st.integers(min_value=0, max_value=len(blob) - 1), label="index")
    mask = data.draw(st.integers(min_value=1, max_value=255), label="mask")
    tampered = bytearray(blob)
    tampered[index] ^= mask
    _assert_fails_without_data(env, bytes(tampered), associated_data)
