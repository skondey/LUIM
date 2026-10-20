"""Property 42: Signed URL integrity (task 6.8).

For any canonical storage path, user id, signing key, TTL and issue time, a URL
from :meth:`MediaSigner.sign` verifies for that path and user at every instant
before its expiry, both from the ``SignedMedia`` fields and from the parsed URL
string. Changing the path, user, expiry or signature, or presenting the URL at or
after expiry, makes verification raise :class:`SignedUrlError` whose message is
always ``media_link_invalid`` (so no content is served and the causes cannot be
told apart). Time comes from an injected clock; nothing sleeps.
"""

from __future__ import annotations

from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from ddi_ai.access.signed_urls import (
    LINK_INVALID,
    MAX_TTL_SECONDS,
    MEDIA_FILE_ROUTE,
    MIN_SIGNING_KEY_BYTES,
    MediaSigner,
    SignedMedia,
    SignedUrlError,
)

ALNUM = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
HEX = "0123456789abcdef"


class FakeClock:
    """Injectable clock: the signer reads ``now`` on every call."""

    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


# Canonical storage keys: [A-Za-z0-9._/-], no leading "/", no empty segment, no
# segment starting with ".".
segments = st.builds(
    lambda head, tail: head + tail,
    st.sampled_from(ALNUM + "_-"),
    st.text(alphabet=ALNUM + "._-", max_size=15),
)
paths = st.lists(segments, min_size=1, max_size=6).map("/".join)
uids = st.text(alphabet=ALNUM + "._:@-", min_size=1, max_size=40)
keys = st.binary(min_size=MIN_SIGNING_KEY_BYTES, max_size=64)
ttls = st.integers(min_value=1, max_value=MAX_TTL_SECONDS)
# Whole seconds of the issue instant; exp stays well within the 12-digit format.
bases = st.integers(min_value=0, max_value=4_000_000_000)
fractions = st.floats(min_value=0.0, max_value=0.999, allow_nan=False, allow_infinity=False)


def _issue(key: bytes, ttl: int, base: int, frac: float, path: str, uid: str) -> tuple[FakeClock, MediaSigner, SignedMedia]:
    clock = FakeClock(base + frac)
    signer = MediaSigner(key, ttl_seconds=ttl, clock=clock)
    signed = signer.sign(path, uid)
    assert signed.exp == base + ttl
    return clock, signer, signed


def _parse_url(url: str) -> tuple[str, str, str, str]:
    parts = urlsplit(url)
    prefix = MEDIA_FILE_ROUTE + "/"
    assert parts.path.startswith(prefix)
    query = parse_qs(parts.query, strict_parsing=True)
    return unquote(parts.path[len(prefix):]), query["u"][0], query["exp"][0], query["sig"][0]


def _assert_rejected(signer: MediaSigner, path: object, uid: object, exp: object, sig: object) -> SignedUrlError:
    with pytest.raises(SignedUrlError) as excinfo:
        signer.verify(path, uid, exp, sig)
    # Every failure looks the same to the caller (Req 7.7).
    assert str(excinfo.value) == LINK_INVALID
    return excinfo.value


# Feature: paid-access-security-and-assistant, Property 42: Signed URL integrity
@settings(max_examples=200)
@given(key=keys, ttl=ttls, base=bases, frac=fractions, path=paths, uid=uids, data=st.data())
def test_signed_url_verifies_for_bound_subject_and_path_until_expiry(key, ttl, base, frac, path, uid, data):
    """**Validates: Requirements 7.6, 7.7**"""
    clock, signer, signed = _issue(key, ttl, base, frac, path, uid)

    # Any instant from issue up to (but excluding) expiry.
    elapsed = data.draw(st.integers(min_value=0, max_value=ttl - 1), label="elapsed")
    clock.now = base + frac + elapsed
    assert clock.now < signed.exp

    verified = signer.verify(signed.path, signed.uid, signed.exp, signed.sig)
    assert (verified.path, verified.uid, verified.exp) == (path, uid, signed.exp)

    url_path, url_uid, url_exp, url_sig = _parse_url(signed.url)
    assert (url_path, url_uid) == (path, uid)
    verified = signer.verify(url_path, url_uid, url_exp, url_sig)
    assert (verified.path, verified.uid, verified.exp) == (path, uid, signed.exp)

    # At or after expiry the same URL is refused.
    clock.now = signed.exp + data.draw(
        st.floats(min_value=0.0, max_value=10 * MAX_TTL_SECONDS, allow_nan=False, allow_infinity=False),
        label="after_expiry",
    )
    assert _assert_rejected(signer, url_path, url_uid, url_exp, url_sig).reason == "expired"
    _assert_rejected(signer, signed.path, signed.uid, signed.exp, signed.sig)


def _tampered_path(path: str):
    other = paths.filter(lambda p: p != path)
    non_canonical = st.sampled_from(["/" + path, path + "/", "./" + path, path + "/..", path.replace("/", "//", 1) + "/x"])
    return st.one_of(other, non_canonical.filter(lambda p: p != path))


def _tampered_sig(sig: str):
    def flip(args: tuple[int, str]) -> str:
        index, char = args
        return sig[:index] + char + sig[index + 1:]

    one_char = st.tuples(st.integers(min_value=0, max_value=len(sig) - 1), st.sampled_from(HEX)).map(flip)
    return st.one_of(
        one_char,
        st.text(alphabet=HEX, min_size=64, max_size=64),
        st.just(sig.upper()),
        st.just(sig[:-1]),
        st.just(sig + "0"),
    ).filter(lambda s: s != sig)


# Feature: paid-access-security-and-assistant, Property 42: Signed URL integrity
@settings(max_examples=300)
@given(
    key=keys,
    ttl=ttls,
    base=bases,
    frac=fractions,
    path=paths,
    uid=uids,
    field=st.sampled_from(["path", "uid", "exp", "sig"]),
    data=st.data(),
)
def test_tampered_signed_url_is_rejected(key, ttl, base, frac, path, uid, field, data):
    """**Validates: Requirements 7.6, 7.7**"""
    clock, signer, signed = _issue(key, ttl, base, frac, path, uid)
    elapsed = data.draw(st.integers(min_value=0, max_value=ttl - 1), label="elapsed")
    clock.now = base + frac + elapsed

    url_path, url_uid, url_exp, url_sig = _parse_url(signed.url)
    # Untampered, the URL is valid at this instant, so any refusal below is due to the change.
    signer.verify(url_path, url_uid, url_exp, url_sig)

    values = {"path": url_path, "uid": url_uid, "exp": url_exp, "sig": url_sig}
    if field == "path":
        values["path"] = data.draw(_tampered_path(path), label="path")
    elif field == "uid":
        values["uid"] = data.draw(uids.filter(lambda u: u != uid), label="uid")
    elif field == "exp":
        # A different expiry value, earlier or later (including ones still in the future).
        new_exp = data.draw(st.integers(min_value=0, max_value=10**12 - 1).filter(lambda e: e != signed.exp), label="exp")
        values["exp"] = data.draw(st.sampled_from([new_exp, str(new_exp)]), label="exp_form")
    else:
        values["sig"] = data.draw(_tampered_sig(url_sig), label="sig")

    _assert_rejected(signer, values["path"], values["uid"], values["exp"], values["sig"])


# Feature: paid-access-security-and-assistant, Property 42: Signed URL integrity
@settings(max_examples=100)
@given(key=keys, other_key=keys, ttl=ttls, base=bases, frac=fractions, path=paths, uid=uids)
def test_signed_url_from_another_key_is_rejected(key, other_key, ttl, base, frac, path, uid):
    """A signature forged without ``DDI_SIGNING_KEY`` does not verify.

    **Validates: Requirements 7.6, 7.7**
    """
    # HMAC zero-pads keys shorter than the block size, so keys differing only by
    # trailing NUL bytes are the same key; they are not a forgery.
    assume(key.rstrip(b"\x00") != other_key.rstrip(b"\x00"))
    clock, signer, _ = _issue(key, ttl, base, frac, path, uid)
    forged = MediaSigner(other_key, ttl_seconds=ttl, clock=clock).sign(path, uid)
    assert _assert_rejected(signer, forged.path, forged.uid, forged.exp, forged.sig).reason == "bad_signature"
