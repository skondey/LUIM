"""Browser automation for web demos (task 17.2; Req 4.6).

A :class:`BrowserDemo` is a validated list of steps (``goto``, ``click``,
``fill``, ``press``, ``wait_for``, ``screenshot``, ``scroll``).
:class:`PlaywrightBrowserRunner` plays it in headless Chromium at 1920x1080,
records a ``.webm`` video of the session, takes screenshots at key steps and
times every step (seconds from the start of the recording).

Safety:

* Every ``goto`` URL must be http(s), carry no ``user:password@``, and (when
  ``allow_domains`` is set) be on an allowed domain or its subdomain. At run
  time the URL also passes :func:`ddi_ai.research.search.ensure_safe_url`
  (public addresses only, DNS checked), and so does every request the page
  makes (redirects and sub-resources to private / metadata addresses are
  aborted).
* No credential entry: ``fill`` into a password-looking selector is rejected
  when the demo is validated, and at run time a field with
  ``type=password`` or a password ``autocomplete`` is refused. Values that
  look like secrets are rejected too.
* Downloads are refused and service workers blocked.

Like the terminal demos, nothing is staged: a failing step is recorded as a
failure (the video up to that point is kept) and the lesson gets flagged.

Setup (Playwright is optional; the rest of DDI-Ai works without it)::

    pip install playwright==1.64.0
    python -m playwright install chromium

In Docker use the official image ``mcr.microsoft.com/playwright/python:v1.64.0-noble``
(browsers preinstalled) or run ``python -m playwright install --with-deps chromium``
in the image build.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator

from ddi_ai.demo.executor import REDACTED, redact
from ddi_ai.models.base import DomainModel
from ddi_ai.research.search import FetchError, UnsafeURLError, ensure_safe_url, is_public_ip
from ddi_ai.utils.proactor import run_with_subprocess_support

logger = logging.getLogger(__name__)

VIEWPORT_WIDTH = 1920
VIEWPORT_HEIGHT = 1080
MAX_STEPS = 50
MAX_TIMEOUT_MS = 30_000
DEFAULT_TIMEOUT_MS = 10_000
MAX_URL_CHARS = 2000
VIDEO_FILE = "browser.webm"
SCREENSHOT_DIR = "screenshots"
INSTALL_HINT = "pip install playwright==1.64.0 && python -m playwright install chromium"

_PASSWORD_SELECTOR = re.compile(r"(?i)pass(word|wd|phrase)?\b|pwd|\bpin\b|secret|\botp\b|one-time-code|credential")
_PASSWORD_AUTOCOMPLETE = frozenset({"current-password", "new-password", "one-time-code"})
_NO_NETWORK_SCHEMES = frozenset({"data", "blob", "about"})


class BrowserDemoError(RuntimeError):
    """A browser demo could not run."""


class BrowserUnavailableError(BrowserDemoError):
    """Playwright or its Chromium build is not installed."""


class CredentialEntryError(BrowserDemoError):
    """A step tried to type into a password / credential field."""


# ================================================================ URL checks


def _host_allowed(host: str, allow_domains: Sequence[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in allow_domains)


def normalize_domains(domains: Sequence[str]) -> list[str]:
    out: list[str] = []
    for d in domains:
        d = str(d).strip().lower().rstrip(".")
        if d.startswith("*."):
            d = d[2:]
        if not d or "/" in d or ":" in d:
            raise ValueError(f"allow_domains entries must be bare host names: {d!r}")
        if d not in out:
            out.append(d)
    return out


def check_url(url: str, allow_domains: Sequence[str] = ()) -> str:
    """Static checks for a navigation URL (no DNS). Returns the URL; raises ``ValueError``."""
    url = str(url).strip()
    if not url or len(url) > MAX_URL_CHARS:
        raise ValueError("URL must be 1-2000 characters")
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError as exc:
        raise ValueError(f"invalid URL: {url!r}") from exc
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"only http/https URLs are allowed: {url!r}")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URLs with embedded credentials are not allowed")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise ValueError(f"URL has no host: {url!r}")
    if host == "localhost" or host.endswith(".localhost"):
        raise ValueError(f"local host not allowed: {host}")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not is_public_ip(host):
            raise ValueError(f"non-public address not allowed: {host}")
    if allow_domains and not _host_allowed(host, allow_domains):
        raise ValueError(f"host {host!r} is not in allow_domains {list(allow_domains)}")
    return url


def _looks_secret(value: str) -> bool:
    return REDACTED in redact(value)


# ================================================================ steps


class _Step(DomainModel):
    label: str | None = Field(default=None, max_length=200)  # what the narration says here
    screenshot: bool = False  # take a screenshot after this step (key moment)


class GotoStep(_Step):
    action: Literal["goto"] = "goto"
    url: str
    wait_until: Literal["load", "domcontentloaded", "networkidle", "commit"] = "load"


class ClickStep(_Step):
    action: Literal["click"] = "click"
    selector: str = Field(min_length=1, max_length=500)


class FillStep(_Step):
    action: Literal["fill"] = "fill"
    selector: str = Field(min_length=1, max_length=500)
    value: str = Field(max_length=500)

    @field_validator("selector")
    @classmethod
    def _no_password_selector(cls, value: str) -> str:
        if _PASSWORD_SELECTOR.search(value):
            raise ValueError("credential entry is not allowed in demos (password-like field)")
        return value

    @field_validator("value")
    @classmethod
    def _no_secret_value(cls, value: str) -> str:
        if _looks_secret(value):
            raise ValueError("fill value looks like a secret; demos never enter credentials")
        return value


class PressStep(_Step):
    action: Literal["press"] = "press"
    key: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9+_ -]+$")
    selector: str | None = Field(default=None, max_length=500)  # None: the focused element


class WaitForStep(_Step):
    action: Literal["wait_for"] = "wait_for"
    selector: str | None = Field(default=None, max_length=500)  # None: wait for the page load state
    state: Literal["attached", "visible", "hidden", "detached"] = "visible"
    timeout_ms: int = Field(default=DEFAULT_TIMEOUT_MS, ge=100, le=MAX_TIMEOUT_MS)


class ScreenshotStep(_Step):
    action: Literal["screenshot"] = "screenshot"
    name: str = Field(default="shot", pattern=r"^[a-z0-9][a-z0-9_-]{0,40}$")
    full_page: bool = False


class ScrollStep(_Step):
    action: Literal["scroll"] = "scroll"
    dx: int = Field(default=0, ge=-10_000, le=10_000)
    dy: int = Field(default=600, ge=-10_000, le=10_000)


BrowserStep = Annotated[
    GotoStep | ClickStep | FillStep | PressStep | WaitForStep | ScreenshotStep | ScrollStep,
    Field(discriminator="action"),
]


class BrowserDemo(DomainModel):
    """A web demo: steps played in order. The first step must be a ``goto``."""

    title: str = Field(default="Web demo", max_length=200)
    steps: list[BrowserStep] = Field(min_length=1, max_length=MAX_STEPS)
    allow_domains: list[str] = Field(default_factory=list)
    step_timeout_ms: int = Field(default=DEFAULT_TIMEOUT_MS, ge=100, le=MAX_TIMEOUT_MS)

    @field_validator("allow_domains")
    @classmethod
    def _domains(cls, value: list[str]) -> list[str]:
        return normalize_domains(value)

    @model_validator(mode="after")
    def _urls(self) -> BrowserDemo:
        if not isinstance(self.steps[0], GotoStep):
            raise ValueError("the first step must be a goto")
        for i, step in enumerate(self.steps, 1):
            if isinstance(step, GotoStep):
                try:
                    step.url = check_url(step.url, self.allow_domains)
                except ValueError as exc:
                    raise ValueError(f"step {i}: {exc}") from exc
        return self


# ================================================================ results


@dataclass
class StepResult:
    index: int
    action: str
    label: str
    start_seconds: float  # from the start of the video
    end_seconds: float
    ok: bool = True
    error: str | None = None
    screenshot: str | None = None  # file name under screenshots/
    url: str | None = None  # page URL after the step
    # Element the step interacted with: (x, y, width, height) in video pixels (viewport = video size).
    # Used only to zoom / add a callout in the rendered video (presentation, not content).
    bbox: tuple[float, float, float, float] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BrowserRecording:
    output_dir: Path
    video: Path | None
    screenshots: list[Path]
    steps: list[StepResult]
    duration_seconds: float
    error: str | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return self.error is not None or any(not s.ok for s in self.steps)

    @property
    def review_reasons(self) -> list[str]:
        reasons = [f"browser step {s.index + 1} ({s.action}) failed: {s.error}" for s in self.steps if not s.ok]
        if self.error and not reasons:
            reasons.append(f"browser demo failed: {self.error}")
        return reasons


def describe(step: Any) -> str:
    if step.label:
        return step.label
    if isinstance(step, GotoStep):
        return f"Open {step.url}"
    if isinstance(step, FillStep):
        return f"Type into {step.selector}"
    if isinstance(step, (ClickStep,)):
        return f"Click {step.selector}"
    if isinstance(step, PressStep):
        return f"Press {step.key}"
    if isinstance(step, WaitForStep):
        return f"Wait for {step.selector or 'page load'}"
    if isinstance(step, ScrollStep):
        return "Scroll"
    return "Screenshot"


# ================================================================ runner


def load_playwright() -> Any:
    """``playwright.async_api.async_playwright`` or :class:`BrowserUnavailableError`."""
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise BrowserUnavailableError(f"Playwright is not installed ({INSTALL_HINT})") from exc
    return async_playwright


class _RequestGuard:
    """Aborts requests to non-public hosts; navigations must also match ``allow_domains``."""

    def __init__(self, allow_domains: Sequence[str]) -> None:
        self.allow_domains = list(allow_domains)
        self._safe: dict[str, bool] = {}
        self.blocked: list[str] = []

    async def allowed(self, url: str, *, navigation: bool) -> bool:
        parts = urlsplit(url)
        if parts.scheme in _NO_NETWORK_SCHEMES:
            return True
        host = (parts.hostname or "").lower()
        if navigation and self.allow_domains and not _host_allowed(host, self.allow_domains):
            return False
        key = f"{parts.scheme}://{host}:{parts.port or ''}"
        if key not in self._safe:
            try:
                await ensure_safe_url(url)
                self._safe[key] = True
            except (UnsafeURLError, FetchError):
                self._safe[key] = False
        return self._safe[key]

    async def handle(self, route: Any) -> None:
        request = route.request
        if await self.allowed(request.url, navigation=request.is_navigation_request()):
            await route.continue_()
        else:
            self.blocked.append(request.url[:200])
            await route.abort("blockedbyclient")


BBOX_TIMEOUT_MS = 2000


async def element_box(page: Any, selector: str | None) -> tuple[float, float, float, float] | None:
    """``(x, y, width, height)`` of the first element matching ``selector`` in the viewport, else None.

    Best effort: a missing or hidden element only means no zoom / callout.
    """
    if not selector:
        return None
    try:
        box = await page.locator(selector).first.bounding_box(timeout=BBOX_TIMEOUT_MS)
    except Exception:  # Playwright TimeoutError / Error
        return None
    if not box:
        return None
    x, y, w, h = (float(box.get(k, 0.0)) for k in ("x", "y", "width", "height"))
    if w <= 0 or h <= 0:
        return None
    # Clip to the recorded viewport (the video has the viewport size).
    x0, y0 = max(0.0, x), max(0.0, y)
    x1, y1 = min(float(VIEWPORT_WIDTH), x + w), min(float(VIEWPORT_HEIGHT), y + h)
    if x1 <= x0 or y1 <= y0:
        return None
    return (round(x0, 1), round(y0, 1), round(x1 - x0, 1), round(y1 - y0, 1))


class PlaywrightBrowserRunner:
    """Plays a :class:`BrowserDemo` in headless Chromium and records it."""

    def __init__(self, *, headless: bool = True, slow_mo_ms: int = 150) -> None:
        self.headless = headless
        self.slow_mo_ms = slow_mo_ms  # human-watchable pace in the video

    async def run(self, demo: BrowserDemo, output_dir: str | Path) -> BrowserRecording:
        """Run ``demo``; writes ``browser.webm`` and ``screenshots/*.png`` under ``output_dir``.

        Playwright spawns a driver subprocess. On Windows a SelectorEventLoop
        (used for psycopg async) cannot do that, so there the session runs on
        a ProactorEventLoop in a worker thread.
        """
        async_playwright = load_playwright()
        return await run_with_subprocess_support(lambda: self._run_impl(async_playwright, demo, output_dir))

    async def _run_impl(self, async_playwright: Any, demo: BrowserDemo, output_dir: str | Path) -> BrowserRecording:
        out = Path(output_dir)
        shots_dir = out / SCREENSHOT_DIR
        raw_video_dir = out / ".video"
        shots_dir.mkdir(parents=True, exist_ok=True)
        raw_video_dir.mkdir(parents=True, exist_ok=True)
        guard = _RequestGuard(demo.allow_domains)
        results: list[StepResult] = []
        screenshots: list[Path] = []
        error: str | None = None
        video_path: Path | None = None
        t0 = time.monotonic()

        async with async_playwright() as pw:
            try:
                browser = await pw.chromium.launch(headless=self.headless, slow_mo=self.slow_mo_ms)
            except Exception as exc:  # executable missing, sandbox issues, ...
                raise BrowserUnavailableError(f"could not launch Chromium ({INSTALL_HINT}): {exc}") from exc
            try:
                context = await browser.new_context(
                    viewport={"width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT},
                    record_video_dir=str(raw_video_dir),
                    record_video_size={"width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT},
                    accept_downloads=False,
                    service_workers="block",
                )
                context.set_default_timeout(demo.step_timeout_ms)
                await context.route("**/*", guard.handle)
                page = await context.new_page()
                t0 = time.monotonic()  # the video starts with the page
                for index, step in enumerate(demo.steps):
                    result = StepResult(index, step.action, describe(step), round(time.monotonic() - t0, 3), 0.0)
                    try:
                        if isinstance(step, (ClickStep, FillStep)) or (isinstance(step, PressStep) and step.selector):
                            result.bbox = await element_box(page, step.selector)  # before it may navigate away
                        await self._step(page, step, guard)
                        if isinstance(step, WaitForStep) and step.selector and step.state in ("attached", "visible"):
                            result.bbox = await element_box(page, step.selector)
                        if step.screenshot or isinstance(step, ScreenshotStep):
                            name = step.name if isinstance(step, ScreenshotStep) else step.action
                            path = shots_dir / f"{index + 1:02d}-{name}.png"
                            full = step.full_page if isinstance(step, ScreenshotStep) else False
                            await page.screenshot(path=str(path), full_page=full)
                            screenshots.append(path)
                            result.screenshot = path.name
                        result.url = page.url[:MAX_URL_CHARS]
                    except Exception as exc:  # Playwright TimeoutError, Error, our guards
                        result.ok = False
                        result.error = redact(f"{type(exc).__name__}: {exc}")[:500]
                        error = result.error
                    result.end_seconds = round(time.monotonic() - t0, 3)
                    results.append(result)
                    if not result.ok:
                        break
                video = page.video
                await context.close()  # flushes the video
                if video is not None:
                    video_path = out / VIDEO_FILE
                    await video.save_as(str(video_path))
                    await video.delete()
            finally:
                await browser.close()
        try:
            raw_video_dir.rmdir()
        except OSError:
            pass
        warnings = [f"blocked request: {u}" for u in guard.blocked[:20]]
        return BrowserRecording(
            output_dir=out,
            video=video_path,
            screenshots=screenshots,
            steps=results,
            duration_seconds=results[-1].end_seconds if results else 0.0,
            error=error,
            warnings=warnings,
        )

    async def _step(self, page: Any, step: Any, guard: _RequestGuard) -> None:
        if isinstance(step, GotoStep):
            if not await guard.allowed(step.url, navigation=True):
                raise BrowserDemoError(f"navigation to {step.url} blocked (not a public / allowed host)")
            response = await page.goto(step.url, wait_until=step.wait_until)
            if response is not None and response.status >= 400:
                raise BrowserDemoError(f"{step.url} answered HTTP {response.status}")
        elif isinstance(step, ClickStep):
            await page.locator(step.selector).first.click()
        elif isinstance(step, FillStep):
            field_ = page.locator(step.selector).first
            kind = ((await field_.get_attribute("type")) or "").lower()
            autocomplete = ((await field_.get_attribute("autocomplete")) or "").lower()
            if kind == "password" or autocomplete in _PASSWORD_AUTOCOMPLETE:
                raise CredentialEntryError(f"refusing to type into a credential field ({step.selector})")
            await field_.fill(step.value)
        elif isinstance(step, PressStep):
            if step.selector:
                await page.locator(step.selector).first.press(step.key)
            else:
                await page.keyboard.press(step.key)
        elif isinstance(step, WaitForStep):
            if step.selector:
                await page.locator(step.selector).first.wait_for(state=step.state, timeout=step.timeout_ms)
            else:
                await page.wait_for_load_state("load", timeout=step.timeout_ms)
        elif isinstance(step, ScrollStep):
            await page.mouse.wheel(step.dx, step.dy)
            await page.wait_for_timeout(300)
        # ScreenshotStep: the screenshot is taken by the caller.


__all__ = [
    "BrowserDemo",
    "BrowserDemoError",
    "BrowserRecording",
    "BrowserStep",
    "BrowserUnavailableError",
    "ClickStep",
    "CredentialEntryError",
    "FillStep",
    "GotoStep",
    "PlaywrightBrowserRunner",
    "PressStep",
    "ScreenshotStep",
    "ScrollStep",
    "StepResult",
    "VIDEO_FILE",
    "VIEWPORT_HEIGHT",
    "VIEWPORT_WIDTH",
    "WaitForStep",
    "check_url",
    "load_playwright",
]
