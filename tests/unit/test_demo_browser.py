"""Unit tests for browser demo validation (task 17.2; Req 4.6). No browser is launched."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ddi_ai.demo.browser import (
    VIEWPORT_HEIGHT,
    VIEWPORT_WIDTH,
    BrowserDemo,
    FillStep,
    GotoStep,
    _RequestGuard,
    check_url,
)


def demo(*steps, **kwargs) -> BrowserDemo:
    return BrowserDemo(steps=list(steps), **kwargs)


GOTO = {"action": "goto", "url": "https://hub.docker.com/"}


def test_valid_demo_parses_every_step_kind():
    d = demo(
        GOTO,
        {"action": "fill", "selector": "input[name=q]", "value": "nginx"},
        {"action": "press", "key": "Enter"},
        {"action": "wait_for", "selector": "text=nginx", "timeout_ms": 5000},
        {"action": "click", "selector": "a:has-text('nginx')", "screenshot": True},
        {"action": "scroll", "dy": 800},
        {"action": "screenshot", "name": "result", "full_page": True},
        allow_domains=["docker.com"],
    )
    assert [s.action for s in d.steps] == ["goto", "fill", "press", "wait_for", "click", "scroll", "screenshot"]
    assert isinstance(d.steps[0], GotoStep) and isinstance(d.steps[1], FillStep)
    assert (VIEWPORT_WIDTH, VIEWPORT_HEIGHT) == (1920, 1080)


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "ftp://example.com/x",
        "http://127.0.0.1:8000/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/",
        "http://[::1]/",
        "http://localhost/",
        "https://user:pass@example.com/",
        "https://",
    ],
)
def test_bad_urls_rejected(url):
    with pytest.raises(ValidationError):
        demo({"action": "goto", "url": url})


def test_allow_list_restricts_navigation():
    demo({"action": "goto", "url": "https://docs.docker.com/get-started/"}, allow_domains=["docker.com"])
    with pytest.raises(ValidationError, match="allow_domains"):
        demo({"action": "goto", "url": "https://evil-docker.com/"}, allow_domains=["docker.com"])
    with pytest.raises(ValidationError, match="allow_domains"):
        demo(GOTO, {"action": "goto", "url": "https://example.org/"}, allow_domains=["docker.com"])


def test_first_step_must_be_goto_and_unknown_actions_rejected():
    with pytest.raises(ValidationError, match="first step"):
        demo({"action": "click", "selector": "#x"})
    with pytest.raises(ValidationError):
        demo(GOTO, {"action": "evaluate", "script": "fetch('/')"})
    with pytest.raises(ValidationError):
        demo(GOTO, {"action": "click", "selector": "#x", "force": True})  # unknown key


@pytest.mark.parametrize(
    "selector",
    ["input[type=password]", "#password", "input[name='passwd']", "#user-pwd", "[autocomplete=current-password]", "#otp"],
)
def test_fill_into_password_fields_rejected(selector):
    with pytest.raises(ValidationError, match="credential"):
        demo(GOTO, {"action": "fill", "selector": selector, "value": "anything"})


def test_fill_with_secret_looking_value_rejected():
    with pytest.raises(ValidationError, match="secret"):
        demo(GOTO, {"action": "fill", "selector": "#q", "value": "ghp_abcdefghijklmnopqrstuvwxyz0123"})
    demo(GOTO, {"action": "fill", "selector": "input[name=passenger]", "value": "Ada"})  # not a password field


def test_check_url_returns_clean_url():
    assert check_url("  https://example.com/a?b=1  ") == "https://example.com/a?b=1"


async def test_request_guard_blocks_private_hosts_and_off_list_navigation():
    guard = _RequestGuard(["docker.com"])
    assert await guard.allowed("data:image/png;base64,AAAA", navigation=False)
    assert not await guard.allowed("http://127.0.0.1/x", navigation=False)
    assert not await guard.allowed("http://192.168.1.1/", navigation=True)
    assert not await guard.allowed("https://example.org/", navigation=True)  # off the allow-list, no DNS needed
