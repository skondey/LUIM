"""Unit tests for envelope encryption and the email blind index (Req 13.3, 16.3, 16.9).

Example-based; the round-trip property lives in tests/security/test_crypto_property.py (task 3.2).
"""

from __future__ import annotations

import hashlib
import hmac

import pytest

from ddi_ai.security.crypto import (
    DecryptionError,
    Envelope,
    KeyUnavailableError,
    aad,
    blind_index,
)

KEK = "k" * 40
OTHER_KEK = "o" * 40
INDEX_KEY = "i" * 40
AAD = aad("users", "email_ct", 42)


@pytest.fixture
def env() -> Envelope:
    e = Envelope(KEK)
    e.create_data_key("email")
    return e


# -- envelope ------------------------------------------------------------


def test_round_trip(env):
    ct = env.encrypt("email", "learner@example.com", AAD)
    assert env.decrypt("email", ct, AAD) == b"learner@example.com"
    assert env.decrypt_text("email", ct, AAD) == "learner@example.com"


def test_ciphertext_hides_plaintext_and_uses_fresh_nonce(env):
    plaintext = b"learner@example.com"
    a = env.encrypt("email", plaintext, AAD)
    b = env.encrypt("email", plaintext, AAD)
    assert plaintext not in a
    assert a != b
    assert a[1:13] != b[1:13]  # 96-bit nonce follows the version byte
    assert len(a) == 1 + 12 + len(plaintext) + 16


def test_aad_format():
    assert aad("voice_profiles", "embedding_ct", "u-1") == b"voice_profiles.embedding_ct.u-1"


@pytest.mark.parametrize(
    "other_aad",
    [aad("users", "email_ct", 43), aad("users", "display_name_ct", 42), aad("admins", "email_ct", 42)],
)
def test_wrong_aad_fails(env, other_aad):
    ct = env.encrypt("email", b"secret data", AAD)
    with pytest.raises(DecryptionError):
        env.decrypt("email", ct, other_aad)


def test_any_modified_byte_fails(env):
    ct = env.encrypt("email", b"secret data", AAD)
    for i in range(len(ct)):
        tampered = bytearray(ct)
        tampered[i] ^= 0x01
        with pytest.raises(DecryptionError):
            env.decrypt("email", bytes(tampered), AAD)


@pytest.mark.parametrize("blob", [b"", b"\x01", b"\x01" + b"\x00" * 27])
def test_truncated_blob_fails(env, blob):
    with pytest.raises(DecryptionError):
        env.decrypt("email", blob, AAD)


def test_other_category_key_fails(env):
    env.create_data_key("voice")
    ct = env.encrypt("email", b"secret data", AAD)
    with pytest.raises(DecryptionError):
        env.decrypt("voice", ct, AAD)


def test_missing_category_key():
    e = Envelope(KEK)
    with pytest.raises(KeyUnavailableError):
        e.encrypt("voice", b"x", AAD)
    with pytest.raises(DecryptionError):
        e.decrypt("voice", b"\x01" + b"\x00" * 40, AAD)


def test_decryption_error_carries_no_data(env):
    ct = env.encrypt("email", b"very-secret-value", AAD)
    with pytest.raises(DecryptionError) as exc:
        env.decrypt("email", ct, aad("users", "email_ct", 99))
    assert str(exc.value) == "decryption failed"
    assert exc.value.__cause__ is None
    assert exc.value.__context__ is None


def test_wrapped_keys_reload_under_same_kek(env):
    ct = env.encrypt("email", b"persisted", AAD)
    wrapped = env.wrapped_keys()
    assert set(wrapped) == {"email"}
    reloaded = Envelope(KEK, wrapped)
    assert reloaded.decrypt("email", ct, AAD) == b"persisted"


def test_wrapped_key_is_not_raw_dek(env):
    wrapped = env.wrapped_keys()["email"]
    assert len(wrapped) == 1 + 12 + 32 + 16


def test_wrong_kek_cannot_unwrap(env):
    wrapped = env.wrapped_keys()
    with pytest.raises(DecryptionError):
        Envelope(OTHER_KEK, wrapped)


def test_wrapped_key_bound_to_category(env):
    wrapped = env.wrapped_keys()["email"]
    with pytest.raises(DecryptionError):
        Envelope(KEK, {"voice": wrapped})


def test_create_data_key_never_replaces_existing(env):
    with pytest.raises(ValueError):
        env.create_data_key("email")


@pytest.mark.parametrize("kek", [None, "", "short-kek", b"\x00" * 31])
def test_kek_missing_or_short(kek):
    with pytest.raises(KeyUnavailableError) as exc:
        Envelope(kek)
    assert "DDI_DATA_KEK" in str(exc.value)


def test_from_env(monkeypatch):
    monkeypatch.setenv("DDI_DATA_KEK", KEK)
    e = Envelope.from_env()
    wrapped = e.create_data_key("email")
    assert Envelope(KEK, {"email": wrapped}).has_data_key("email")
    monkeypatch.delenv("DDI_DATA_KEK")
    with pytest.raises(KeyUnavailableError):
        Envelope.from_env()


def test_repr_hides_keys(env):
    text = repr(env)
    assert KEK not in text and "email" in text


# -- blind index ---------------------------------------------------------


def test_blind_index_is_hmac_sha256_of_normalised_email():
    expected = hmac.new(INDEX_KEY.encode(), b"learner@example.com", hashlib.sha256).hexdigest()
    assert blind_index("learner@example.com", INDEX_KEY) == expected
    assert len(expected) == 64


@pytest.mark.parametrize("variant", ["  Learner@Example.COM ", "LEARNER@EXAMPLE.COM", "\tlearner@example.com\n"])
def test_blind_index_trims_and_ignores_case(variant):
    assert blind_index(variant, INDEX_KEY) == blind_index("learner@example.com", INDEX_KEY)


def test_blind_index_has_no_partial_match():
    full = blind_index("learner@example.com", INDEX_KEY)
    assert blind_index("learner@example", INDEX_KEY) != full
    assert blind_index("learner", INDEX_KEY) != full


def test_blind_index_depends_on_key():
    assert blind_index("a@example.com", INDEX_KEY) != blind_index("a@example.com", "j" * 40)


def test_blind_index_reads_env(monkeypatch):
    monkeypatch.setenv("DDI_INDEX_KEY", INDEX_KEY)
    assert blind_index("a@example.com") == blind_index("a@example.com", INDEX_KEY)
    monkeypatch.delenv("DDI_INDEX_KEY")
    with pytest.raises(KeyUnavailableError) as exc:
        blind_index("a@example.com")
    assert "DDI_INDEX_KEY" in str(exc.value)
