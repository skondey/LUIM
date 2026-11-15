"""E2E: the web UI login page renders in a real browser (task 32.3).

Needs the frontend dev server (``cd frontend; npm run dev`` -> http://localhost:5173)
and Playwright with Chromium (``python -m playwright install chromium``).
Skipped when either is missing.
"""

from __future__ import annotations

import os
import urllib.error
import urllib.request

import pytest

from ddi_ai.config.env_names import read

BASE_URL = (read(os.environ, "E2E_UI_URL") or "http://localhost:5173").rstrip("/")
LOGIN_URL = f"{BASE_URL}/login"


def _reachable(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3):  # noqa: S310 - local dev server URL
            return True
    except (urllib.error.URLError, OSError, ValueError):
        return False


def test_login_page_renders() -> None:
    sync_api = pytest.importorskip("playwright.sync_api", reason="pip install playwright")
    if not _reachable(LOGIN_URL):
        pytest.skip(f"frontend not reachable at {LOGIN_URL} (run `npm run dev` in frontend/)")

    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001 - Chromium not installed
            pytest.skip(f"Chromium unavailable: {exc}")
        try:
            page = browser.new_page()
            response = page.goto(LOGIN_URL)
            assert response is not None and response.ok
            password = page.locator("input[type=password]")
            password.first.wait_for(state="visible", timeout=10_000)
            assert password.count() >= 1
        finally:
            browser.close()
