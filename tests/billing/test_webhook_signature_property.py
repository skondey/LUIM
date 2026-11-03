"""Property test: webhook signature verification (Req 9.1).

* ``verify_signature`` accepts a header iff one of its ``v1`` values equals
  ``HMAC-SHA256(secret, "<t>.<raw body>")`` and ``|now - t| <= tolerance``; it
  returns ``t`` on success and raises :class:`SignatureError` with the matching
  reason otherwise.
* Tampering with the body, the secret, the timestamp or the signature of a
  correctly signed, in-tolerance header is always rejected as
  ``signature_mismatch``.
* ``WebhookService.receive`` on a rejected delivery returns 400, stores no
  event, enqueues nothing, changes no Entitlement or Credit and writes exactly
  one ``billing.webhook_rejected`` Audit_Log entry with the reason.
"""

# Feature: paid-access-security-and-assistant, Property 44: Webhook signature verification

from __future__ import annotations

import asyncio
import json
import string

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.billing.webhooks import (
    ACTION_REJECTED,
    SignatureError,
    compute_signature,
    signature_header,
    verify_signature,
)
from tests.billing.test_webhooks import SECRET, T0, Env, checkout, ts

HEX = "0123456789abcdef"
hex_signatures = st.text(alphabet=HEX, min_size=64, max_size=64)
timestamps = st.integers(min_value=0, max_value=10**11)  # at most 12 digits
tolerances = st.integers(min_value=1, max_value=600)
# Secrets as text (the service takes STRIPE_WEBHOOK_SECRET as a string).
secrets = st.text(min_size=1, max_size=80)
# A suffix that really changes the HMAC key (HMAC zero-pads short keys, so no NUL).
secret_suffixes = st.text(alphabet=string.ascii_letters + string.digits + "_-", min_size=1, max_size=8)


def _reason(fn) -> str | None:
    try:
        fn()
    except SignatureError as exc:
        return exc.reason
    return None


# Feature: paid-access-security-and-assistant, Property 44: Webhook signature verification
@settings(max_examples=100, deadline=None)
@given(
    raw=st.binary(max_size=256),
    secret=secrets,
    t=timestamps,
    delta=st.integers(min_value=-1200, max_value=1200),
    tolerance=tolerances,
    decoys=st.lists(hex_signatures, max_size=3),
    include_good=st.booleans(),
    data=st.data(),
)
def test_verify_accepts_iff_some_v1_matches_and_timestamp_in_tolerance(
    raw: bytes, secret: str, t: int, delta: int, tolerance: int, decoys: list[str], include_good: bool, data
) -> None:
    """**Validates: Requirements 9.1**"""
    good = compute_signature(secret, t, raw)
    candidates = decoys + ([good] if include_good else [])
    candidates = data.draw(st.permutations(candidates)) if candidates else []
    header = ",".join([f"t={t}"] + [f"v1={c}" for c in candidates])
    now = float(t + delta)

    if not candidates:
        expected = "malformed_signature"
    elif good not in candidates:
        expected = "signature_mismatch"
    elif abs(delta) > tolerance:
        expected = "timestamp_outside_tolerance"
    else:
        expected = None

    result: list[int] = []
    reason = _reason(lambda: result.append(verify_signature(raw, header, secret, tolerance_s=tolerance, now=now)))
    assert reason == expected
    if expected is None:
        assert result == [t]


# Feature: paid-access-security-and-assistant, Property 44: Webhook signature verification
@settings(max_examples=100, deadline=None)
@given(
    raw=st.binary(max_size=256),
    secret=secrets,
    t=timestamps,
    tolerance=tolerances,
    tamper=st.sampled_from(["none", "body", "secret", "timestamp", "signature"]),
    data=st.data(),
)
def test_any_tampering_is_rejected_as_signature_mismatch(
    raw: bytes, secret: str, t: int, tolerance: int, tamper: str, data
) -> None:
    """**Validates: Requirements 9.1**"""
    signed_t = t
    body, key, header_t = raw, secret, t
    signature = compute_signature(secret, signed_t, raw)
    if tamper == "body":
        if raw and data.draw(st.booleans(), label="flip byte"):
            i = data.draw(st.integers(0, len(raw) - 1), label="byte index")
            body = raw[:i] + bytes([raw[i] ^ data.draw(st.integers(1, 255), label="xor")]) + raw[i + 1 :]
        else:
            body = raw + data.draw(st.binary(min_size=1, max_size=8), label="appended")
    elif tamper == "secret":
        key = secret + data.draw(secret_suffixes, label="secret suffix")
    elif tamper == "timestamp":
        shift = data.draw(st.integers(-tolerance, tolerance).filter(bool), label="shift")
        header_t = t + shift if t + shift >= 0 else t + abs(shift)
    elif tamper == "signature":
        i = data.draw(st.integers(0, 63), label="hex index")
        replacement = data.draw(st.sampled_from([c for c in HEX if c != signature[i]]), label="hex char")
        signature = signature[:i] + replacement + signature[i + 1 :]
    header = f"t={header_t},v1={signature}"
    now = float(header_t)  # always within tolerance of the header's timestamp

    result: list[int] = []
    reason = _reason(lambda: result.append(verify_signature(body, header, key, tolerance_s=tolerance, now=now)))

    if tamper == "none":
        assert reason is None and result == [t]
    else:
        assert reason == "signature_mismatch"


def _receive_case(env: Env, body: bytes, mode: str, skew: int, data) -> tuple[bytes, str | None, str | None]:
    """Payload and header for ``mode`` and the rejection reason expected for it."""
    stamp = ts(env.now) + skew  # |skew| <= tolerance
    if mode == "none":
        return body, signature_header(SECRET, body, stamp), None
    if mode == "body":
        signed = signature_header(SECRET, body, stamp)
        return body + b" " * data.draw(st.integers(1, 4), label="padding"), signed, "signature_mismatch"
    if mode == "secret":
        other = SECRET + data.draw(secret_suffixes, label="secret suffix")
        return body, signature_header(other, body, stamp), "signature_mismatch"
    if mode == "timestamp":
        signed = signature_header(SECRET, body, stamp).split(",", 1)[1]
        return body, f"t={stamp + data.draw(st.sampled_from([-1, 1]), label='t shift')},{signed}", "signature_mismatch"
    if mode == "signature":
        sig = compute_signature(SECRET, stamp, body)
        i = data.draw(st.integers(0, 63), label="hex index")
        sig = sig[:i] + ("0" if sig[i] != "0" else "1") + sig[i + 1 :]
        return body, f"t={stamp},v1={sig}", "signature_mismatch"
    if mode == "stale":
        beyond = env.service.tolerance_s + data.draw(st.integers(1, 10_000), label="beyond")
        stale = ts(env.now) + data.draw(st.sampled_from([-1, 1]), label="sign") * beyond
        return body, signature_header(SECRET, body, stale), "timestamp_outside_tolerance"
    if mode == "missing":
        return body, None, "missing_signature"
    # malformed
    header = data.draw(st.sampled_from([f"v1={compute_signature(SECRET, stamp, body)}", "t=abc,v1=00", "garbage"]))
    return body, header, "malformed_signature"


# Feature: paid-access-security-and-assistant, Property 44: Webhook signature verification
@settings(max_examples=50, deadline=None)
@given(
    suffix=st.text(alphabet=string.ascii_letters + string.digits, min_size=1, max_size=24),
    mode=st.sampled_from(["none", "body", "secret", "timestamp", "signature", "stale", "missing", "malformed"]),
    skew=st.integers(min_value=-300, max_value=300),
    data=st.data(),
)
def test_receive_rejects_without_side_effects_and_audits_once(suffix: str, mode: str, skew: int, data) -> None:
    """**Validates: Requirements 9.1**"""

    async def scenario() -> None:
        env = Env()
        p = await env.purchase("credits-500")
        event_id = f"evt_{suffix}"
        body = json.dumps(
            {"id": event_id, "object": "event", "type": "checkout.session.completed",
             "created": ts(T0), "data": {"object": checkout(p)}}
        ).encode()
        payload, header, expected = _receive_case(env, body, mode, skew, data)

        ack = await env.service.receive(payload, header)

        rejections = [r for r in env.audit.records if r.action == ACTION_REJECTED]
        if expected is None:
            assert (ack.status_code, ack.event_id, ack.duplicate) == (200, event_id, False)
            assert list(env.store.events) == [event_id] and env.queued == [event_id]
            assert rejections == []
            return
        assert (ack.status_code, ack.body()) == (400, {"error": "invalid_signature"})
        assert env.store.events == {} and env.queued == []
        assert len(env.audit.records) == 1 and len(rejections) == 1
        [entry] = rejections
        assert entry.outcome == "failure" and entry.ts == env.now
        assert (entry.details["event_id"], entry.details["reason"]) == (event_id, expected)
        # Nothing to process and no Entitlement or Credit change.
        assert (await env.service.process(event_id)).outcome == "not_found"
        assert env.entitlements.entitlements(p.user_id) == []
        assert env.ledger.entries(p.user_id) == [] and env.ledger.balance(p.user_id) == 0
        assert (await env.purchases.get(p.id)).status == "pending"

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["body", "stale"])
def test_rejection_examples(mode: str) -> None:
    """Fixed examples of the property above (tampered body, stale timestamp)."""

    async def scenario() -> None:
        env = Env()
        body = json.dumps({"id": "evt_fixed", "type": "invoice.paid", "created": ts(T0), "data": {}}).encode()
        header = signature_header(SECRET, body, ts(T0) - (301 if mode == "stale" else 0))
        ack = await env.service.receive(body + (b" " if mode == "body" else b""), header)
        assert ack.status_code == 400 and env.store.events == {}
        [entry] = env.audit.records
        expected = "signature_mismatch" if mode == "body" else "timestamp_outside_tolerance"
        assert (entry.details["event_id"], entry.details["reason"]) == ("evt_fixed", expected)

    asyncio.run(scenario())
