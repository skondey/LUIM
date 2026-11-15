"""Password rule and breached-password check (task 7.1; Req 17.1, 17.2, 17.11).

No network: the Pwned Passwords range API is served by httpx.MockTransport.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from types import SimpleNamespace

import httpx
import pytest

from ddi_ai.accounts import password_policy
from ddi_ai.accounts.breach import (
    BREACH_CHECK_SKIPPED,
    BREACHED_MESSAGE,
    BreachChecker,
    BreachStatus,
    sha1_prefix_suffix,
)
from ddi_ai.config.schema import AuthSection, BreachCheckSection

PASSWORD = "correct horse battery staple"
FULL_HASH = hashlib.sha1(PASSWORD.encode()).hexdigest().upper()


# ------------------------------------------------------------ password rule


@pytest.mark.parametrize(
    "password",
    [
        "a" * 12,
        "a" * 128,
        "with spaces in it",
        "ünïcödé pässwörd",
        "😀" * 12,  # 12 code points, more UTF-8 bytes
        "  leading and trailing  ",
    ],
)
def test_accepts_valid_passwords(password):
    assert password_policy.check(password) is None
    assert password_policy.is_valid(password)


@pytest.mark.parametrize("password", ["", "a" * 11, "a" * 129])
def test_rejects_wrong_length(password):
    problem = password_policy.check(password)
    assert problem is not None
    assert problem.reason == "length"
    assert problem.code == "password_policy"


@pytest.mark.parametrize(
    "password",
    [
        "tab\tinside password",
        "newline\ninside password",
        "null\x00inside password",
        "zero\u200bwidth space here",
        "nbsp\u00a0is not printable",
    ],
)
def test_rejects_non_printable(password):
    problem = password_policy.check(password)
    assert problem is not None
    assert problem.reason == "characters"


def test_rejects_non_string():
    assert password_policy.check(None) is not None
    assert password_policy.check(b"a" * 20) is not None


def test_message_names_length_and_character_rule():
    msg = password_policy.check("short").message
    assert "12" in msg and "128" in msg and "printable" in msg


# ----------------------------------------------------------- breach check


def range_server(body: str, *, status: int = 200, seen: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, text=body)

    return httpx.MockTransport(handler)


def test_sha1_split():
    prefix, suffix = sha1_prefix_suffix(PASSWORD)
    assert prefix + suffix == FULL_HASH
    assert len(prefix) == 5 and len(suffix) == 35


async def test_breached_password_is_reported():
    _, suffix = sha1_prefix_suffix(PASSWORD)
    body = f"0000000000000000000000000000000000A:3\r\n{suffix}:42\r\nFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF:1"
    result = await BreachChecker(transport=range_server(body)).check(PASSWORD)
    assert result.status is BreachStatus.BREACHED
    assert result.breached and result.code == "password_breached"
    assert result.message == BREACHED_MESSAGE


async def test_suffix_match_is_case_insensitive():
    _, suffix = sha1_prefix_suffix(PASSWORD)
    result = await BreachChecker(transport=range_server(f"{suffix.lower()}:7")).check(PASSWORD)
    assert result.breached


async def test_absent_password_is_clean():
    body = "0000000000000000000000000000000000A:3\r\nFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF:1"
    result = await BreachChecker(transport=range_server(body)).check(PASSWORD)
    assert result.status is BreachStatus.CLEAN
    assert result.code is None and result.message is None


async def test_padding_entry_with_zero_count_is_clean():
    _, suffix = sha1_prefix_suffix(PASSWORD)
    result = await BreachChecker(transport=range_server(f"{suffix}:0")).check(PASSWORD)
    assert result.status is BreachStatus.CLEAN


async def test_only_prefix_leaves_the_server():
    seen: list[httpx.Request] = []
    await BreachChecker(transport=range_server("ABC:1", seen=seen)).check(PASSWORD)
    (request,) = seen
    prefix, suffix = sha1_prefix_suffix(PASSWORD)
    assert request.method == "GET"
    assert str(request.url) == f"https://api.pwnedpasswords.com/range/{prefix}"
    assert request.headers["Add-Padding"] == "true"
    sent = str(request.url) + str(dict(request.headers)) + request.content.decode()
    assert suffix not in sent and FULL_HASH not in sent and PASSWORD not in sent


async def test_disabled_sends_no_request():
    seen: list[httpx.Request] = []
    checker = BreachChecker(enabled=False, transport=range_server("", seen=seen))
    result = await checker.check(PASSWORD)
    assert result.status is BreachStatus.DISABLED
    assert seen == []


async def test_server_error_fails_open_and_records_skip(caplog):
    reasons: list[str] = []
    checker = BreachChecker(transport=range_server("oops", status=503), on_skipped=reasons.append)
    with caplog.at_level(logging.WARNING, logger="ddi_ai.accounts.breach"):
        result = await checker.check(PASSWORD)
    assert result.skipped and result.skip_reason == "http_503"
    assert not result.breached
    assert reasons == ["http_503"]
    assert BREACH_CHECK_SKIPPED in caplog.text
    assert PASSWORD not in caplog.text
    assert FULL_HASH not in caplog.text
    assert sha1_prefix_suffix(PASSWORD)[0] not in caplog.text


async def test_connection_error_fails_open():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable", request=request)

    result = await BreachChecker(transport=httpx.MockTransport(handler)).check(PASSWORD)
    assert result.skipped and result.skip_reason == "ConnectError"


async def test_unparseable_body_fails_open():
    result = await BreachChecker(transport=range_server("<html>captive portal</html>")).check(PASSWORD)
    assert result.skipped and result.skip_reason == "malformed_response"


async def test_slow_response_times_out_and_fails_open(caplog):
    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200, text="ABC:1")

    reasons: list[str] = []
    checker = BreachChecker(timeout_s=0.05, transport=httpx.MockTransport(handler), on_skipped=reasons.append)
    loop = asyncio.get_running_loop()
    started = loop.time()
    with caplog.at_level(logging.WARNING, logger="ddi_ai.accounts.breach"):
        result = await checker.check(PASSWORD)
    assert loop.time() - started < 1.0
    assert result.skipped and result.skip_reason == "timeout"
    assert reasons == ["timeout"]
    assert PASSWORD not in caplog.text and FULL_HASH not in caplog.text


async def test_shared_client_is_used():
    _, suffix = sha1_prefix_suffix(PASSWORD)
    async with httpx.AsyncClient(transport=range_server(f"{suffix}:1")) as client:
        result = await BreachChecker(client=client).check(PASSWORD)
    assert result.breached


def test_from_config_reads_breach_check_section():
    config = SimpleNamespace(
        auth=AuthSection(breach_check=BreachCheckSection(enabled=False, timeout_s=1.5)),
        app=SimpleNamespace(name="LUIM"),
    )
    checker = BreachChecker.from_config(config)
    assert checker.enabled is False
    assert checker.timeout_s == 1.5
    assert checker._user_agent == "LUIM-Auth-Service"


def test_default_timeout_is_three_seconds():
    assert BreachCheckSection().timeout_s == 3.0
    assert BreachChecker().timeout_s == 3.0
