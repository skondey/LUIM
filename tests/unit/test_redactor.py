"""Example tests for the Log_Redactor (Req 6.2, 15.7, 20.3, 20.6, 20.9, 27.5)."""

from __future__ import annotations

import logging
import uuid

import pytest

from ddi_ai.security.redactor import (
    REDACTED,
    REDACTION_FAILED,
    RedactingFilter,
    is_sensitive_key,
    mask_email,
    redact,
    redact_text,
    replacement_record,
)

# ------------------------------------------------------------------ text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("contact alice@example.com today", "contact a***@example.com today"),
        ("<Bob.Smith@Mail.Example.co.uk>", "<B***@Mail.Example.co.uk>"),
        ("a@example.org", "a***@example.org"),
    ],
)
def test_emails_keep_first_local_character_and_domain(text, expected):
    assert redact_text(text) == expected
    assert mask_email(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("password=hunter2 user=bob", f"password={REDACTED} user=bob"),
        ('{"password": "hunter2", "user": "bob"}', f'{{"password": "{REDACTED}", "user": "bob"}}'),
        ("{'refresh_token': 'abc.def'}", f"{{'refresh_token': '{REDACTED}'}}"),
        ("Authorization: Bearer abc.def-123", f"Authorization: {REDACTED}"),
        ("Cookie: session=abc123; theme=dark", f"Cookie: {REDACTED}"),
        ("x-api-key: k3y-value", f"x-api-key: {REDACTED}"),
        ("mfa_code=123456 recovery_code=ABCD-EFGH", f"mfa_code={REDACTED} recovery_code={REDACTED}"),
        ("STRIPE_WEBHOOK_SECRET=whsec_abcdefgh12345678", f"STRIPE_WEBHOOK_SECRET={REDACTED}"),
        ("sent Bearer abcdef123456 upstream", f"sent Bearer {REDACTED} upstream"),
    ],
)
def test_secret_values_are_replaced(text, expected):
    assert redact_text(text) == expected


def test_token_query_values_are_masked():
    assert (
        redact_text("GET /verify?token=abc123&next=/home 200")
        == f"GET /verify?token={REDACTED}&next=/home 200"
    )
    assert (
        redact_text("redirect https://app.example/reset?token=s3cr3t")
        == f"redirect https://app.example/reset?token={REDACTED}"
    )


def test_url_credentials_jwt_and_api_keys():
    assert (
        redact_text("db postgresql://ddi:s3cretpw@db.internal:5432/ddi")
        == f"db postgresql://ddi:{REDACTED}@db.internal:5432/ddi"
    )
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"
    assert redact_text(f"jwt {jwt} end") == f"jwt {REDACTED} end"
    assert redact_text("key sk-ant-api03-abcdefghijklmnopqrstuvwxyz") == f"key {REDACTED}"


@pytest.mark.parametrize(
    "card",
    ["4111 1111 1111 1111", "4111-1111-1111-1111", "4222222222222", "4000123412341234123"],
)
def test_card_like_numbers_are_replaced(card):
    assert redact_text(f"card {card} ok") == f"card {REDACTED} ok"


@pytest.mark.parametrize("phone", ["+1 (555) 123-4567", "555.123.4567", "07700 900123", "5551234"])
def test_phone_numbers_are_replaced(phone):
    assert redact_text(f"call {phone} now") == f"call {REDACTED} now"


@pytest.mark.parametrize("ip", ["203.0.113.7", "10.0.0.1", "2001:db8::1", "::1"])
def test_ip_addresses_are_replaced(ip):
    assert redact_text(f"client {ip} connected") == f"client {REDACTED} connected"


def test_assistant_message_masks_email_phone_and_card():
    message = "Reach me at bob.smith@example.co.uk or +44 20 7946 0958, card 5500-0000-0000-0004"
    assert redact_text(message) == f"Reach me at b***@example.co.uk or {REDACTED}, card {REDACTED}"


@pytest.mark.parametrize(
    "text",
    [
        "run 123e4567-e89b-12d3-a456-426614174000 at 2024-01-15T10:30:00Z",
        "took 0.001234 s, status 404, max_tokens=4096",
        "sha256 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
        "plain text with no personal data",
    ],
)
def test_ids_timestamps_and_ordinary_text_are_kept(text):
    assert redact_text(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "alice@example.com called +1 (555) 123-4567 from 10.0.0.1",
        "Authorization: Bearer abc\npassword='unterminated",
        "GET /verify?token=abc&email=bob@example.org card 4111111111111111",
        "dict(token=abc) [x] password=[abc] api_key=sk-abcdefghijklmnopqrstu",
    ],
)
def test_redact_text_is_idempotent(text):
    once = redact_text(text)
    assert redact_text(once) == once


# ------------------------------------------------------------ structured


def test_structured_record_is_redacted_without_mutating_input():
    record = {
        "event": "login",
        "email": "alice@example.com",
        "password": "hunter2",
        "headers": {"Authorization": "Bearer abc", "Cookie": "sid=1", "Accept": "text/html"},
        "max_tokens": 4096,
        "attempts": ["from 10.0.0.1", 3],
        "alice@example.com": True,
        "note": None,
    }
    original = {**record, "headers": dict(record["headers"])}

    assert redact(record) == {
        "event": "login",
        "email": "a***@example.com",
        "password": REDACTED,
        "headers": {"Authorization": REDACTED, "Cookie": REDACTED, "Accept": "text/html"},
        "max_tokens": 4096,
        "attempts": [f"from {REDACTED}", 3],
        "a***@example.com": True,
        "note": None,
    }
    assert record == original
    assert redact(redact(record)) == redact(record)


@pytest.mark.parametrize(
    "key",
    ["password", "accessToken", "refresh_tokens", "X-API-Key", "Set-Cookie", "mfa_code", "otp",
     "recovery_codes", "STRIPE_WEBHOOK_SECRET", "DDI_DATA_KEK", "authorization",
     # Display_Name and Milestone_Text (luim design Data Models, Req 24.9).
     "display_name", "displayName", "DISPLAY_NAME", "milestone_text", "milestoneText", "milestone_text_ct"],
)
def test_sensitive_keys(key):
    assert is_sensitive_key(key)


def test_display_name_and_milestone_text_are_masked():
    # Req 24.9: structured values are replaced whole; quoted free-text values too.
    record = {"user": {"displayName": "Ada Lovelace", "milestone_text": "Finish season 2"}, "course": "docker"}
    assert redact(record) == {"user": {"displayName": REDACTED, "milestone_text": REDACTED}, "course": "docker"}
    assert redact_text('saved display_name="Ada Lovelace"') == f'saved display_name="{REDACTED}"'


@pytest.mark.parametrize(
    "key", ["max_tokens", "prompt_tokens", "tokenizer", "footprint", "email", "status_code", "code", ""]
)
def test_non_sensitive_keys(key):
    assert not is_sensitive_key(key)


# --------------------------------------------------------------- logging


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def capture():
    def make(log_filter: RedactingFilter | None = None):
        logger = logging.getLogger(f"ddi.test.redactor.{uuid.uuid4().hex}")
        logger.propagate = False
        logger.setLevel(logging.DEBUG)
        handler = _ListHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        handler.addFilter(log_filter or RedactingFilter())
        logger.addHandler(handler)
        loggers.append((logger, handler))
        return logger, handler

    loggers: list[tuple[logging.Logger, logging.Handler]] = []
    yield make
    for logger, handler in loggers:
        logger.removeHandler(handler)


def test_filter_redacts_message_args_and_extra(capture):
    logger, handler = capture()
    logger.warning(
        "login %s from %s",
        "alice@example.com",
        "10.1.2.3",
        extra={"password": "pw", "user": {"email": "bob@example.org"}, "attempt": 2},
    )

    (record,) = handler.records
    assert record.getMessage() == f"login a***@example.com from {REDACTED}"
    assert record.args == ()
    assert record.password == REDACTED
    assert record.user == {"email": "b***@example.org"}
    assert record.attempt == 2


def test_filter_redacts_exception_text(capture):
    logger, handler = capture()
    try:
        raise ValueError("bad token=abc123 for alice@example.com")
    except ValueError:
        logger.exception("request failed")

    (record,) = handler.records
    assert record.exc_info is None
    output = handler.format(record)
    assert "ValueError" in output
    assert "token=abc123" not in output and "alice@example.com" not in output
    assert f"token={REDACTED}" in output and "a***@example.com" in output


class _Unprintable:
    def __str__(self) -> str:
        raise RuntimeError("cannot render")


def test_filter_failure_writes_only_replacement_record(capture):
    logger, handler = capture()
    logger.error("value %s", _Unprintable(), extra={"email": "alice@example.com"})

    (record,) = handler.records
    message = record.getMessage()
    assert message.startswith(REDACTION_FAILED)
    assert f"component={logger.name}" in message and "level=ERROR" in message
    assert record.levelname == "ERROR"
    assert record.name == logger.name
    assert record.redaction_failed is True
    assert record.utc_timestamp.endswith("Z")
    assert not hasattr(record, "email")
    assert "alice" not in handler.format(record)


def test_filter_failure_from_redactor_is_replaced(capture):
    def broken(_value):
        raise ValueError("redactor bug")

    logger, handler = capture(RedactingFilter(redactor=broken))
    logger.info("hello %s", "alice@example.com")

    (record,) = handler.records
    assert record.getMessage().startswith(REDACTION_FAILED)
    assert record.levelname == "INFO"
    assert "alice" not in handler.format(record)


def test_replacement_record_fields():
    assert replacement_record("ERROR", "ddi.api", 0.0) == {
        "level": "ERROR",
        "timestamp": "1970-01-01T00:00:00.000Z",
        "component": "ddi.api",
        "message": REDACTION_FAILED,
    }

def test_uvicorn_access_record_keeps_args_and_still_redacts_token():
    """uvicorn's AccessFormatter unpacks five args; the filter must keep them, redacted, not empty them."""
    from uvicorn.logging import AccessFormatter

    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("203.0.113.9:5000", "GET", "/api/auth/verify?token=abc123SECRET", "1.1", 200),
        None,
    )
    assert RedactingFilter().filter(record) is True
    assert len(record.args) == 5

    line = AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False).format(record)
    assert "200 OK" in line and "GET /api/auth/verify?token=" in line
    assert f"token={REDACTED}" in line and "abc123SECRET" not in line
    assert "Traceback" not in line and REDACTION_FAILED not in line
