"""Property test for the Log_Redactor (Req 15.7, 20.3, 20.6, 27.5).

Log records are built from fragments that each carry one kind of sensitive
value (email, password / token / MFA / recovery code, cookie, authorization
header, bearer token, JWT, API key, URL credentials, card-like number, phone
number, IPv4 / IPv6 address) between ordinary words. Each fragment sits on its
own line, so a header value (which runs to the end of its line) cannot swallow
a neighbour whose masked form the test expects to see. The same values feed
structured records and the stdlib logging filter.

Every raw secret contains a digit or a hyphen, and the text that survives
redaction has neither digit runs nor an ``@`` that is not preceded by the
email mask, so "no raw value is a substring of the output" is meaningful.
"""

from __future__ import annotations

import copy
import ipaddress
import logging
import re
from collections.abc import Iterator, Mapping
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.security.redactor import (
    API_KEY_RE,
    BEARER_RE,
    CARD_RE,
    EMAIL_MASK,
    EMAIL_RE,
    IPV4_RE,
    JWT_RE,
    PHONE_RE,
    REDACTED,
    URL_CREDENTIALS_RE,
    RedactingFilter,
    redact,
    redact_text,
)

# Fragment = (text, raw values that must not survive, masked forms that must appear)
Fragment = tuple[str, list[str], list[str]]

FILLER = st.sampled_from(["login", "event", "request", "handled", "retry", "ok", "done"])
SECRET = st.from_regex(r"[A-Za-z0-9]{3,10}[0-9][A-Za-z0-9]{3,10}", fullmatch=True)
TOKEN = st.from_regex(r"[A-Za-z0-9._\-]{3,10}[0-9][A-Za-z0-9._\-]{3,10}", fullmatch=True)
MFA_CODE = st.from_regex(r"[0-9]{6}", fullmatch=True)
RECOVERY_CODE = st.from_regex(r"[A-Z0-9]{4}-[A-Z0-9]{4}", fullmatch=True)
JWT = st.from_regex(r"eyJ[A-Za-z0-9]{6,12}\.[A-Za-z0-9]{6,12}\.[A-Za-z0-9]{6,12}", fullmatch=True)
API_KEY = st.one_of(
    st.from_regex(r"sk-(ant-api03-|proj-)?[A-Za-z0-9]{20,28}", fullmatch=True),
    st.from_regex(r"(sk|rk)_(live|test)_[A-Za-z0-9]{12,28}", fullmatch=True),
    st.from_regex(r"whsec_[A-Za-z0-9]{12,28}", fullmatch=True),
    st.from_regex(r"gh[pousr]_[A-Za-z0-9]{20,28}", fullmatch=True),
    st.from_regex(r"xox[abprs]-[A-Za-z0-9]{10,28}", fullmatch=True),
    st.from_regex(r"AKIA[0-9A-Z]{16}", fullmatch=True),
    st.from_regex(r"AIza[0-9A-Za-z]{35}", fullmatch=True),
)

# Free-text keys whose values are secrets (passwords, tokens, API keys, webhook secrets, MFA / recovery codes).
KV_KEYS = [
    "password",
    "access_token",
    "refresh_token",
    "verification_token",
    "api_key",
    "x-api-key",
    "client_secret",
    "STRIPE_WEBHOOK_SECRET",
    "mfa_code",
    "recovery_code",
    "otp",
    "session_id",
]
KV_FORMATS = ["{k}={v}", "{k}: {v}", '{k}="{v}"', '{{"{k}": "{v}"}}', "{{'{k}': '{v}'}}"]
HEADER_FORMATS = [
    "Authorization: Bearer {v}",
    "Authorization: Basic {v}",
    "Proxy-Authorization: Bearer {v}",
    "Cookie: sid={v}; theme=dark",
    "Set-Cookie: session={v}; Path=/; HttpOnly",
]
# Structured field names whose whole value must be replaced.
SENSITIVE_FIELDS = [
    "password",
    "accessToken",
    "refresh_token",
    "mfa_code",
    "recovery_codes",
    "api_key",
    "client_secret",
    "otp",
    "X-API-Key",
    "Set-Cookie",
    "session_id",
]

_IPV6_TOKEN_RE = re.compile(r"(?<![0-9A-Za-z:])[0-9A-Fa-f:]{2,39}(?![0-9A-Za-z:])")


# ---------------------------------------------------------------- values


@st.composite
def emails(draw) -> tuple[str, str]:
    """(address, expected mask: first local character + mask + @ + full domain)."""
    local = draw(st.from_regex(r"[a-z0-9]{1,8}(\.[a-z0-9]{1,8})?", fullmatch=True))
    domain = draw(st.from_regex(r"[a-z]{2,10}(\.[a-z]{2,10}){1,2}", fullmatch=True))
    return f"{local}@{domain}", f"{local[0]}{EMAIL_MASK}@{domain}"


@st.composite
def cards(draw) -> str:
    """13-19 digits, grouped by four, joined by nothing, spaces or hyphens."""
    length = draw(st.integers(13, 19))
    digits = draw(st.text("0123456789", min_size=length, max_size=length))
    sep = draw(st.sampled_from(["", " ", "-"]))
    return sep.join(digits[i : i + 4] for i in range(0, length, 4))


@st.composite
def phones(draw) -> str:
    """Phone numbers of 7+ digits with spaces, hyphens, dots, parentheses or a leading plus."""
    style = draw(st.sampled_from(["plain", "grouped", "international"]))
    if style == "plain":
        return draw(st.from_regex(r"[0-9]{7,12}", fullmatch=True))
    if style == "grouped":
        groups = [draw(st.from_regex(r"[0-9]{4}", fullmatch=True))]
        groups += draw(st.lists(st.from_regex(r"[0-9]{3,4}", fullmatch=True), min_size=1, max_size=3))
        # Two dot-separated groups read as a decimal (kept by design), so dots need 3+ groups.
        sep = draw(st.sampled_from([" ", "-", "."] if len(groups) >= 3 else [" ", "-"]))
        return sep.join(groups)
    country = draw(st.from_regex(r"[0-9]{1,2}", fullmatch=True))
    area = draw(st.from_regex(r"[0-9]{3}", fullmatch=True))
    exchange = draw(st.from_regex(r"[0-9]{3}", fullmatch=True))
    line = draw(st.from_regex(r"[0-9]{4}", fullmatch=True))
    return f"+{country} ({area}) {exchange}-{line}"


# "::" carries no data and IPv4-mapped forms print as dotted quads on newer Pythons.
IPV6 = st.ip_addresses(v=6).filter(lambda a: a.ipv4_mapped is None and str(a) != "::" and "." not in str(a))
IPS = st.one_of(st.ip_addresses(v=4), IPV6).map(str)


# ------------------------------------------------------------- fragments


@st.composite
def email_fragments(draw) -> Fragment:
    address, masked = draw(emails())
    return f"contact {address}", [address], [masked]


@st.composite
def key_value_fragments(draw) -> Fragment:
    key = draw(st.sampled_from(KV_KEYS))
    value = draw(st.one_of(SECRET, MFA_CODE, RECOVERY_CODE))
    return draw(st.sampled_from(KV_FORMATS)).format(k=key, v=value), [value], []


@st.composite
def header_fragments(draw) -> Fragment:
    value = draw(SECRET)
    return draw(st.sampled_from(HEADER_FORMATS)).format(v=value), [value], []


@st.composite
def credential_fragments(draw) -> Fragment:
    kind = draw(st.sampled_from(["bearer", "query", "url", "jwt", "api_key"]))
    if kind == "bearer":
        value = draw(TOKEN)
        return f"sent Bearer {value} upstream", [value], []
    if kind == "query":
        value = draw(SECRET)
        return f"GET /verify?token={value}&next=/home", [value], []
    if kind == "url":
        value = draw(SECRET)
        return f"db postgresql://ddi:{value}@db.internal/app", [value], []
    value = draw(JWT if kind == "jwt" else API_KEY)
    return f"{kind} {value}", [value], []


def _with_digits(value: str) -> list[str]:
    return [value, "".join(char for char in value if char.isdigit())]


FRAGMENTS = st.one_of(
    email_fragments(),
    key_value_fragments(),
    header_fragments(),
    credential_fragments(),
    cards().map(lambda card: (f"card {card}", _with_digits(card), [])),
    phones().map(lambda phone: (f"call {phone}", _with_digits(phone), [])),
    IPS.map(lambda ip: (f"client {ip} connected", [ip], [])),
)


@st.composite
def log_texts(draw) -> Fragment:
    """A multi-line free-text log message, one sensitive fragment per line."""
    lines: list[str] = []
    raw: list[str] = []
    masked: list[str] = []
    for text, fragment_raw, fragment_masked in draw(st.lists(FRAGMENTS, min_size=1, max_size=6)):
        lines.append(f"{draw(FILLER)} {text} {draw(FILLER)}")
        raw += fragment_raw
        masked += fragment_masked
    return "\n".join(lines), raw, masked


@st.composite
def structured_records(draw) -> tuple[dict[str, Any], list[str], list[str]]:
    """A structured log record mixing sensitive fields, PII values, an email key and free text."""
    message, raw, masked = draw(log_texts())
    record: dict[str, Any] = {"event": draw(FILLER), "message": message, "attempts": draw(st.integers(0, 99))}

    for key in draw(st.lists(st.sampled_from(SENSITIVE_FIELDS), min_size=1, max_size=4, unique=True)):
        value = draw(
            st.one_of(SECRET, RECOVERY_CODE, st.integers(100_000, 999_999), st.lists(SECRET, min_size=1, max_size=3))
        )
        record[key] = value
        raw += [str(item) for item in (value if isinstance(value, list) else [value])]

    bearer, cookie = draw(TOKEN), draw(SECRET)
    record["headers"] = {"Authorization": f"Bearer {bearer}", "Cookie": f"sid={cookie}", "Accept": "text/html"}
    raw += [bearer, cookie]

    (address, address_mask), (key_address, key_mask) = draw(emails()), draw(emails())
    ip, phone, card = draw(IPS), draw(phones()), draw(cards())
    record["user"] = {"email": address, "ip": ip, "phone": phone, "card": card}
    record["seen"] = {key_address: True}
    raw += [address, key_address, ip, *_with_digits(phone), *_with_digits(card)]
    masked += [address_mask, key_mask]
    return record, raw, masked


# ---------------------------------------------------------------- checks


def _strings(value: Any) -> Iterator[str]:
    """Every key and leaf of a redacted structure, as text."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _strings(item)
    elif value is not None:
        yield str(value)


def _assert_matches_no_pattern(text: str) -> None:
    """The output matches none of the configured secret and PII patterns (Req 20.6)."""
    assert API_KEY_RE.search(text) is None, text
    assert JWT_RE.search(text) is None, text
    assert BEARER_RE.search(text) is None, text
    assert CARD_RE.search(text) is None, text
    assert IPV4_RE.search(text) is None, text
    for match in URL_CREDENTIALS_RE.finditer(text):
        assert match.group("password") == REDACTED, text
    for match in EMAIL_RE.finditer(text):
        assert match.group("local")[1:] == EMAIL_MASK, text  # masked: first character only
    for match in PHONE_RE.finditer(text):
        assert sum(char.isdigit() for char in match.group(0)) < 7, text
    for match in _IPV6_TOKEN_RE.finditer(text):
        token = match.group(0)
        if token.count(":") < 2 or not token.strip(":"):
            continue
        try:
            ipaddress.IPv6Address(token)
        except ValueError:
            continue
        raise AssertionError(f"IPv6 address survived redaction: {text!r}")


def _assert_redacted(outputs: list[str], raw: list[str], masked: list[str]) -> None:
    joined = "\n".join(outputs)
    for value in raw:
        assert value not in joined, (value, joined)
    for value in masked:
        assert value in joined, (value, joined)
    for text in outputs:
        _assert_matches_no_pattern(text)


# ----------------------------------------------------------------- tests


# Feature: paid-access-security-and-assistant, Property 67: Log redaction
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(log_texts())
def test_free_text_log_redaction_property(sample):
    """**Validates: Requirements 15.7, 20.3, 20.6, 27.5**"""
    text, raw, masked = sample

    output = redact_text(text)

    _assert_redacted([output], raw, masked)
    assert redact_text(output) == output  # idempotent
    assert redact(text) == output


# Feature: paid-access-security-and-assistant, Property 67: Log redaction
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(structured_records())
def test_structured_log_redaction_property(sample):
    """**Validates: Requirements 15.7, 20.3, 20.6, 27.5**"""
    record, raw, masked = sample
    original = copy.deepcopy(record)

    output = redact(record)

    assert record == original  # pure: the input is not mutated
    _assert_redacted(list(_strings(output)), raw, masked)
    assert redact(output) == output  # idempotent


# Feature: paid-access-security-and-assistant, Property 67: Log redaction
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(log_texts(), structured_records())
def test_logging_filter_redaction_property(message_sample, context_sample):
    """**Validates: Requirements 15.7, 20.3, 20.6, 27.5**"""
    text, message_raw, message_masked = message_sample
    context, context_raw, context_masked = context_sample
    record = logging.LogRecord("ddi.test.redactor", logging.WARNING, __file__, 1, "%s", (text,), None)
    record.__dict__["context"] = context  # as logger.warning(..., extra={"context": ...}) would
    log_filter = RedactingFilter()

    assert log_filter.filter(record) is True
    message = record.getMessage()
    assert message == redact_text(text)
    assert record.args == ()
    assert record.context == redact(context)
    _assert_redacted(
        [message, *_strings(record.context)],
        message_raw + context_raw,
        message_masked + context_masked,
    )

    # Filtering an already redacted record changes nothing.
    assert log_filter.filter(record) is True
    assert record.getMessage() == message
    assert record.context == redact(context)
