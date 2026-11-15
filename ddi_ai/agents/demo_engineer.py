"""Demo Engineer sub-agent (task 17.3; Req 5.4, 4.3, 4.6).

Records the real screen demo of one lesson for the video pipeline:

1. **Scope.** Reads ``courses/<slug>/scripts/<lesson_id>.json`` (task 9.2).
   Only a technical, non-physical-skill lesson with ``screen_capture`` demo
   sections gets a capture; everything else returns ``None`` (slides,
   animations and worked examples are made elsewhere). Demo-heavy scripts have
   several screen_capture sections (``demo_01``, ``demo_02``, ...): all of them
   are recorded in ONE sandbox session (setup once, then each section's
   commands in script order). The session is stored whole as ``terminal.cast``
   and cut into ``<section_id>.cast`` per section (same events, rebased; see
   :func:`~ddi_ai.demo.executor.split_recording`); shots reference the section
   casts. A lesson with one section keeps the single ``terminal.cast`` and its
   original fingerprint, so earlier clean recordings are still reused.
2. **Extract.** Terminal commands come from the demo section's terminal
   samples (``samples[].commands``). Browser steps come from an explicit
   ``browser_steps`` list on the demo section, or else from the http(s) URLs
   the script names in the demo narration / marker attributes (open the page,
   screenshot, scroll, screenshot). URLs used by terminal commands are not
   browser steps. No URLs: no browser run.
3. **Execute.** Commands run in a sandbox built from
   ``courses/<slug>/sandboxes/<lesson_id>.json`` (task 16.3), or a minimal
   spec for the environment the commands need, via
   :class:`~ddi_ai.demo.executor.DemoExecutor`. The sandbox is torn down in
   ``finally``. Browser steps run with
   :class:`~ddi_ai.demo.browser.PlaywrightBrowserRunner`.
4. **Store** under ``courses/<slug>/demos/<lesson_id>/``: ``terminal.cast``,
   ``browser.webm``, ``screenshots/*.png`` and ``shotlist.json`` (ordered
   shots with source file, start / end in that media, the script section id,
   and failure flags). Old files of the lesson are removed first.

Output is never invented. A failing command or step is stored as it
happened and the shot list gets ``review_required: true`` with the reasons;
so does a screen_capture lesson with nothing recordable.

Off-camera setup (:mod:`ddi_ai.demo.setup`). On-camera commands that would
fail in a fresh sandbox (placeholders such as ``IMAGE``, ``docker stop web``
with no ``web``, ``docker build`` / ``compose up`` without the files) get a
:class:`~ddi_ai.demo.setup.DemoSetupPlan` from one LLM call
(:class:`~ddi_ai.agents.demo_setup.DemoSetupPlanner`, only with ``llm=``):
setup / teardown commands run in the sandbox around the recording and never
appear in the cast, extra starter files, and placeholder substitutions. The
plan is cached in ``demos/<lesson_id>/setup.json`` (resumes reuse it).
Substituted commands are written back into the lesson script so script and
recording match (flagged for review when that is not possible).

* **Egress.** Pulls, builds from remote base images, ``compose up`` and
  package installs need outbound network: the sandbox gets ``allow_egress``
  when ``sandbox.network_enabled`` is true; otherwise nothing is recorded and
  the demo is flagged "needs outbound network: set DDI__SANDBOX__NETWORK_ENABLED=true".
* **Retry once.** A failed setup or on-camera command triggers one more
  derivation with the failure output, a fresh sandbox and one more recording.
  Every attempt is listed in the shot list.
* **Resume.** A clean shot list for the same commands / spec is reused; a
  flagged (or stale) one is recorded again, and a clean re-recording replaces
  it, which clears its QA review item.

CLI::

    python -m ddi_ai.agents.demo_engineer --slug docker --lesson s01e01 [--no-browser] [--no-llm] [--force]
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import re
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field, ValidationError, model_validator

from ddi_ai.agents.demo_setup import DemoSetupPlanner
from ddi_ai.agents.sandbox_builder import InstallSandboxSpec, install_spec_key, sandbox_spec_key
from ddi_ai.agents.scriptwriter import LessonScriptDocument, script_keys
from ddi_ai.config.schema import SandboxSection
from ddi_ai.demo.setup import (
    NETWORK_HINT,
    SHIM_DIR,
    DemoSetupPlan,
    SetupRejected,
    apply_substitutions,
    egress_reasons,
    scan_placeholders,
    setup_reasons,
    with_builtin_shims,
)
from ddi_ai.demo.browser import (
    SCREENSHOT_DIR,
    VIDEO_FILE,
    BrowserDemo,
    BrowserDemoError,
    BrowserRecording,
    PlaywrightBrowserRunner,
    check_url,
)
from ddi_ai.demo.executor import DemoExecutionError, DemoExecutor, TerminalRecording, redact, split_recording
from ddi_ai.llm.client import LLMClient
from ddi_ai.llm.errors import LLMAccountError, LLMConfigError, LLMError
from ddi_ai.models.base import DomainModel, utc_now
from ddi_ai.sandbox.backend import SandboxBackendError
from ddi_ai.sandbox.manager import SandboxError, SandboxManager
from ddi_ai.sandbox.models import DEFAULT_IMAGE, SandboxSpec, SandboxTask, StarterFile, safe_relative_path
from ddi_ai.sandbox.starter import load_starter_files, load_validator
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

DEMOS_DIR = "demos"
TERMINAL_FILE = "terminal.cast"
SHOTLIST_FILE = "shotlist.json"
SETUP_FILE = "setup.json"  # cached off-camera setup plan; survives re-recording
SCHEMA_VERSION = 1
# setup.json version; 2 = learner shares the dind netns + /workspace/.local/bin on PATH.
CACHE_SCHEMA_VERSION = 2
DEFAULT_SETUP_TIMEOUT = 300.0  # pulls / builds run off camera and may be slow
MAX_ATTEMPTS = 2
MAX_TAIL_CHARS = 800
MAX_BROWSER_URLS = 3
DEMO_TTL_MINUTES = 15
DEMO_STUDENT = "demo-engineer"
_EPS = 1e-6

_URL = re.compile(r"https?://[^\s<>\"'`)\]}]+")
# First word of a command -> sandbox environment (checked in this order).
_ENV_BY_TOOL: tuple[tuple[str, frozenset[str]], ...] = (
    ("docker", frozenset({"docker", "docker-compose"})),
    ("git", frozenset({"git"})),
    ("node", frozenset({"node", "npm", "npx"})),
    ("python", frozenset({"python", "python3", "pip", "pip3", "pytest"})),
    ("sql", frozenset({"sqlite3"})),
)

SpecSource = Literal["saved", "minimal", "none"]
SetupSource = Literal["none", "cache", "llm", "llm_retry"]


class DemoEngineerError(RuntimeError):
    """The lesson script is missing or unreadable."""


# ================================================================ shot list


class DemoShot(DomainModel):
    """One shot of recorded media, in playback order."""

    id: str
    order: int = Field(ge=1)
    kind: Literal["terminal", "browser"]
    source: str | None  # file inside demos/<lesson_id>/; None when no media was produced
    section_id: str  # script section (shot_03, ...) this footage illustrates
    label: str
    media_start_seconds: float = Field(ge=0)
    media_end_seconds: float = Field(ge=0)
    status: str  # ok / failed / timed_out / error / skipped
    failed: bool
    exit_code: int | None = None
    error: str | None = None
    screenshot: str | None = None  # screenshots/<file>.png
    # Browser shots: element interacted with, (x, y, w, h) in video pixels (zoom / callout only).
    bbox: list[float] | None = None

    @model_validator(mode="after")
    def _order(self) -> DemoShot:
        if self.media_end_seconds + _EPS < self.media_start_seconds:
            raise ValueError(f"{self.id}: media_end_seconds before media_start_seconds")
        return self


class SetupStep(DomainModel):
    """One off-camera setup command as it really ran (not in the cast)."""

    command: str  # redacted
    exit_code: int | None = None
    timed_out: bool = False
    duration_seconds: float = 0.0
    output_tail: str = ""  # end of stdout + stderr, redacted

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


class DemoAttempt(DomainModel):
    """One recording attempt (a fresh sandbox each)."""

    attempt: int = Field(ge=1)
    setup_source: SetupSource = "none"
    setup_commands: list[str] = Field(default_factory=list)
    recorded_commands: list[str] = Field(default_factory=list)
    setup: list[SetupStep] = Field(default_factory=list)
    recorded: bool = False  # a cast was produced
    ok: bool = False  # setup and every on-camera command succeeded
    failure: str | None = None


class DemoSetupCache(DomainModel):
    """``courses/<slug>/demos/<lesson_id>/setup.json``: the plan, reused on resume."""

    schema_version: int = CACHE_SCHEMA_VERSION  # older caches are ignored (re-derived)
    lesson_id: str
    spec_key: str
    commands: list[str]  # on-camera commands the plan was derived for (as in the script then)
    recorded_commands: list[str]  # the same after substitutions
    source: Literal["llm", "llm_retry"] = "llm"
    plan: DemoSetupPlan
    last_ok: bool | None = None  # outcome of the last attempt with this plan; False: not reused
    generated_at: str = Field(default_factory=lambda: utc_now().isoformat())


class DemoSectionRecord(DomainModel):
    """One screen_capture section of the lesson and the media recorded for it."""

    section_id: str
    demo_id: str | None = None  # demo_01, demo_02, ... (demo-heavy scripts)
    concept: str = ""
    start_seconds: float = Field(default=0.0, ge=0)
    end_seconds: float = Field(default=0.0, ge=0)
    commands: list[str] = Field(default_factory=list)  # as recorded (after substitutions)
    cast: str | None = None  # <section_id>.cast (terminal.cast when the lesson has one section)
    browser_video: str | None = None


class ShotList(DomainModel):
    """``courses/<slug>/demos/<lesson_id>/shotlist.json``."""

    schema_version: int = SCHEMA_VERSION
    course_slug: str
    lesson_id: str
    lesson_title: str = ""
    section_id: str
    section_start_seconds: float = Field(ge=0)
    section_end_seconds: float = Field(ge=0)
    environment: str | None = None
    sandbox_spec: SpecSource = "none"
    terminal: str | None = None  # terminal.cast
    browser_video: str | None = None  # browser.webm
    screenshots: list[str] = Field(default_factory=list)
    shots: list[DemoShot] = Field(default_factory=list)
    review_required: bool = False
    review_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # Off-camera setup (never in the cast) and what was recorded.
    script_commands: list[str] = Field(default_factory=list)  # as the script had them before this run
    recorded_commands: list[str] = Field(default_factory=list)  # after substitutions
    substitutions: dict[str, str] = Field(default_factory=dict)
    script_updated: bool = False  # substitutions written back into the lesson script
    setup_source: SetupSource = "none"
    setup_commands: list[str] = Field(default_factory=list)
    teardown_commands: list[str] = Field(default_factory=list)
    setup_files: list[str] = Field(default_factory=list)
    needs_network: list[str] = Field(default_factory=list)  # why the demo needs egress
    attempts: list[DemoAttempt] = Field(default_factory=list)
    fingerprint: str = ""  # commands + browser steps + sandbox spec; a clean match is reused on resume
    generated_at: str = Field(default_factory=lambda: utc_now().isoformat())
    # Every screen_capture section, in script order (recorded in one sandbox session).
    # Shot lists written before multi-section demos have none (one section: section_id).
    sections: list[DemoSectionRecord] = Field(default_factory=list)

    @property
    def section_ids(self) -> list[str]:
        return [s.section_id for s in self.sections] or [self.section_id]

    @model_validator(mode="after")
    def _monotonic(self) -> ShotList:
        if [s.order for s in self.shots] != list(range(1, len(self.shots) + 1)):
            raise ValueError("shot order must be 1..n")
        last_end: dict[str | None, float] = {}
        for shot in self.shots:
            prev = last_end.get(shot.source)
            if prev is not None and shot.media_start_seconds + _EPS < prev:
                raise ValueError(f"{shot.id} starts before the previous shot of {shot.source} ends")
            last_end[shot.source] = shot.media_end_seconds
        return self


@dataclass
class DemoResult:
    shotlist: ShotList
    keys: list[str] = field(default_factory=list)  # storage keys written
    terminal: TerminalRecording | None = None
    browser: BrowserRecording | None = None
    reused: bool = False  # an earlier clean recording was kept (resume)
    llm_cost_usd: Decimal = Decimal("0")

    @property
    def review_required(self) -> bool:
        return self.shotlist.review_required


@dataclass
class _TerminalOutcome:
    terminal: TerminalRecording | None = None
    reasons: list[str] = field(default_factory=list)
    attempts: list[DemoAttempt] = field(default_factory=list)
    plan: DemoSetupPlan | None = None
    plan_source: SetupSource = "none"
    recorded: list[str] = field(default_factory=list)
    needs_network: list[str] = field(default_factory=list)


@dataclass
class _Run:
    """Result of one sandbox run (worker thread)."""

    terminal: TerminalRecording | None = None
    error: str | None = None  # the sandbox / recording could not run at all
    setup: list[SetupStep] = field(default_factory=list)
    setup_failure: str | None = None


def demo_prefix(slug: str, lesson_id: str) -> str:
    return f"courses/{slug}/{DEMOS_DIR}/{lesson_id}"


# ================================================================ extraction


def demo_section(script: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for section in script.get("sections") or []:
        if isinstance(section, Mapping) and section.get("section") == "demo":
            return section
    return None


def _is_screen_capture(section: Mapping[str, Any]) -> bool:
    attrs = section.get("attrs") or {}
    return (attrs.get("demo") or section.get("shot")) == "screen_capture"


def screen_capture_sections(script: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Every demo section of a technical lesson that gets a real screen capture, in script order.

    Demo-heavy scripts have several (``demo_01``, ``demo_02``, ...); older scripts one.
    Physical-skill and non-technical lessons have none.
    """
    if script.get("physical_skill") or not script.get("technical", False):
        return []
    return [
        s for s in script.get("sections") or []
        if isinstance(s, Mapping) and s.get("section") == "demo" and _is_screen_capture(s)
    ]  # fmt: skip


def screen_capture_section(script: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The first screen_capture demo section, else None.

    With several screen_capture sections the returned mapping carries the
    samples of all of them, so callers that check "every demo command was
    recorded" (QA accuracy) see every command.
    """
    sections = screen_capture_sections(script)
    if not sections:
        return None
    if len(sections) == 1:
        return sections[0]
    merged = dict(sections[0])
    merged["samples"] = [sample for s in sections for sample in s.get("samples") or []]
    return merged


def demo_commands(section: Mapping[str, Any]) -> list[str]:
    """Terminal commands of the demo section, in script order."""
    commands: list[str] = []
    for sample in section.get("samples") or []:
        if not isinstance(sample, Mapping) or sample.get("kind") != "terminal":
            continue
        listed = [str(c).strip() for c in sample.get("commands") or [] if str(c).strip()]
        if not listed:  # older scripts: derive from the code like the scriptwriter does
            for line in str(sample.get("code") or "").splitlines():
                line = line.strip()
                line = line[2:].strip() if line.startswith("$ ") else line
                if line and not line.startswith("#"):
                    listed.append(line)
        commands += listed
    return commands


def demo_urls(section: Mapping[str, Any], commands: Sequence[str] = ()) -> list[str]:
    """http(s) URLs named by the demo narration / marker attributes (not those used by commands)."""
    text = " ".join([str(section.get("narration") or ""), *map(str, (section.get("attrs") or {}).values())])
    in_commands = " ".join(commands)
    urls: list[str] = []
    for match in _URL.findall(text):
        url = match.rstrip(".,;:!?")
        if url not in urls and url not in in_commands:
            urls.append(url)
    return urls


def browser_demo_for(
    section: Mapping[str, Any],
    commands: Sequence[str],
    *,
    allow_domains: Sequence[str] = (),
    warnings: list[str],
) -> BrowserDemo | None:
    """Explicit ``browser_steps`` of the section, else open each named URL. None when there is nothing."""
    explicit = section.get("browser_steps")
    if explicit:
        try:
            return BrowserDemo(title="Web demo", steps=explicit, allow_domains=list(allow_domains))
        except ValidationError as exc:
            warnings.append(f"browser_steps rejected: {_first_error(exc)}")
            return None
    steps: list[dict[str, Any]] = []
    for url in demo_urls(section, commands):
        try:
            check_url(url, allow_domains)
        except ValueError as exc:
            warnings.append(f"browser URL skipped: {exc}")
            continue
        steps += [
            {"action": "goto", "url": url, "label": f"Open {url}", "screenshot": True},
            {"action": "scroll", "dy": 600, "label": "Scroll down", "screenshot": True},
        ]
        if len(steps) >= 2 * MAX_BROWSER_URLS:
            break
    if not steps:
        return None
    try:
        return BrowserDemo(title="Web demo", steps=steps, allow_domains=list(allow_domains))
    except ValidationError as exc:
        warnings.append(f"browser demo rejected: {_first_error(exc)}")
        return None


def _first_error(exc: ValidationError) -> str:
    errors = exc.errors()
    return str(errors[0].get("msg")) if errors else str(exc)


def infer_demo_environment(commands: Sequence[str]) -> str:
    tools = {c.split()[0].lower() for c in commands if c.split()}
    for env, names in _ENV_BY_TOOL:
        if tools & names:
            return env
    return "linux-shell"


def minimal_spec(lesson_id: str, title: str, commands: Sequence[str]) -> SandboxSpec:
    """Smallest valid sandbox for recording these commands (no LLM)."""
    env = infer_demo_environment(commands)
    validator = load_validator(env)
    docker = env == "docker"
    return SandboxSpec(
        lesson_id=lesson_id,
        title=title or f"Demo for {lesson_id}",
        environment=env,  # type: ignore[arg-type]
        image=DEFAULT_IMAGE[env],
        starter_files=load_starter_files(env),
        tasks=[
            SandboxTask(
                id="demo",
                title="Record the lesson demo",
                instruction="Sandbox used to record the lesson demo.",
                validator_id=validator.id,
            )
        ],
        validators=[validator],
        ttl_minutes=DEMO_TTL_MINUTES,
        requires_dind=docker,
        registry=docker,
        source="fallback",
        notes=["minimal demo-recording sandbox (no saved sandbox spec for this lesson)"],
    )


# ================================================================ setup helpers


def _spec_key(spec: SandboxSpec) -> str:
    """What a setup plan depends on: environment, images, sidecars and starter files."""
    payload = {
        "environment": spec.environment,
        "image": spec.image,
        "dind": spec.requires_dind,
        "registry": spec.registry,
        "files": sorted((f.path, hashlib.sha256(f.content.encode("utf-8")).hexdigest()[:12]) for f in spec.starter_files),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _files(spec: SandboxSpec, plan: DemoSetupPlan | None) -> dict[str, str]:
    files = {f.path: f.content for f in spec.starter_files}
    if plan is not None:
        files.update(plan.starter_files)
    return files


def _run_spec(spec: SandboxSpec, plan: DemoSetupPlan | None, *, allow_egress: bool) -> SandboxSpec:
    """The lesson spec plus the plan's starter files, with egress only when the demo needs it.

    Raises ``ValueError`` (``ValidationError``) when the merged spec is invalid.
    """
    data = spec.model_dump(mode="json")
    if plan is not None and plan.starter_files:
        merged = {f["path"]: f for f in data["starter_files"]}
        for path, content in plan.starter_files.items():
            # Tools in /workspace/.local/bin (first on the learner PATH) must be executable.
            executable = safe_relative_path(path).startswith(SHIM_DIR + "/")
            merged[path] = StarterFile(path=path, content=content, executable=executable).model_dump(mode="json")
        data["starter_files"] = list(merged.values())
    data["allow_egress"] = allow_egress
    return SandboxSpec.model_validate(data)


def _network_reason(need: Sequence[str]) -> str:
    shown = "; ".join(need[:3]) + (" ..." if len(need) > 3 else "")
    return f"{NETWORK_HINT} ({shown})"


def _placeholder_reasons(commands: Sequence[str], plan: DemoSetupPlan | None) -> list[str]:
    found = scan_placeholders(commands, plan.setup_commands if plan else ())
    return [
        f"unresolved placeholder(s) {', '.join(tokens)} in `{commands[i]}`; the script needs a concrete name"
        for i, tokens in found.items()
    ]


def _tail(text: str, limit: int = MAX_TAIL_CHARS) -> str:
    text = text.strip()
    return text if len(text) <= limit else "..." + text[-limit:]


def _failure_context(terminal: TerminalRecording) -> str:
    """The first failed on-camera command with its real output (for the retry prompt)."""
    for c in terminal.commands:
        if c.failed:
            detail = c.error or ("timed out" if c.timed_out else f"exit code {c.exit_code}")
            output = _tail(f"{c.stdout}\n{c.stderr}")
            return f"on-camera command {c.index + 1} `{c.command}` failed ({detail}):\n{output}".rstrip()
    return "the recording failed"


# ================================================================ agent


class DemoEngineer:
    name = "demo_engineer"

    def __init__(
        self,
        storage: FileStorage,
        manager: SandboxManager | None = None,
        *,
        browser_runner: PlaywrightBrowserRunner | None = None,
        enable_browser: bool = True,
        allow_domains: Sequence[str] = (),
        command_timeout: float = 60.0,
        max_wait_seconds: float = 3.0,
        sandbox_config: SandboxSection | None = None,
        llm: LLMClient | None = None,
        setup_timeout: float = DEFAULT_SETUP_TIMEOUT,
        product_name: str | None = None,
    ) -> None:
        self.storage = storage
        self._manager = manager
        self.product_name = product_name  # the run's Product_Name for demo notices (Req 1.9)
        self.sandbox_config = sandbox_config
        self.browser_runner = browser_runner
        self.enable_browser = enable_browser
        self.allow_domains = list(allow_domains)
        self.command_timeout = command_timeout
        self.max_wait_seconds = max_wait_seconds
        self.setup_timeout = setup_timeout
        self.llm = llm
        # Without an LLM no setup is derived (cached plans are still used).
        self.planner = DemoSetupPlanner(llm) if llm is not None else None

    @property
    def _config(self) -> SandboxSection:
        """The ``sandbox`` config of the manager that will run the sandbox."""
        if self._manager is not None:
            return self._manager.config
        return self.sandbox_config or SandboxSection()

    @property
    def network_enabled(self) -> bool:
        return bool(self._config.network_enabled)

    @property
    def manager(self) -> SandboxManager:
        if self._manager is None:  # Docker is only needed when there is something to run
            self._manager = SandboxManager(config=self.sandbox_config)
        return self._manager

    # ------------------------------------------------------------ public

    async def build(
        self,
        slug: str,
        lesson_id: str,
        script: LessonScriptDocument | Mapping[str, Any] | None = None,
        *,
        force: bool = False,
    ) -> DemoResult | None:
        """Record the lesson's demo; None when the lesson has no screen-capture demo.

        A clean earlier recording of the same commands / spec is reused unless
        ``force``; a flagged one is always recorded again.
        """
        raw = self.load_script(slug, lesson_id, script)
        sections = screen_capture_sections(raw)
        if not sections:
            logger.info("%s/%s: no screen_capture demo, nothing to record", slug, lesson_id)
            return None
        install = self.load_install_spec(slug, lesson_id)
        if install is not None:
            # An install lesson is never recorded in the regular sandbox, where the tool is already
            # installed: that would show an "install" that did not happen.
            reason = install.blocked_reason or (
                "install lesson blocked: the Demo_Engineer has no install-capable sandbox runner"
            )
            raise DemoEngineerError(f"{slug}/{lesson_id}: demo_missing: {reason}")

        warnings: list[str] = []
        reasons: list[str] = []
        title = str(raw.get("lesson_title") or lesson_id)
        section = sections[0]
        section_id = str(section.get("id") or "demo")
        section_ids = [str(s.get("id") or f"demo_{i:02d}") for i, s in enumerate(sections, 1)]
        multi = len(sections) > 1
        per_section = [demo_commands(s) for s in sections]
        commands = [c for cmds in per_section for c in cmds]
        browser_demos: list[BrowserDemo | None] = [
            browser_demo_for(s, cmds, allow_domains=self.allow_domains, warnings=warnings)
            if self.enable_browser
            else None
            for s, cmds in zip(sections, per_section, strict=True)
        ]
        prefix = demo_prefix(slug, lesson_id)
        spec: SandboxSpec | None = None
        spec_source: SpecSource = "none"
        if commands:
            spec, spec_source = self.load_spec(slug, lesson_id, title, commands, warnings)

        if not force:
            fp = self._lesson_fingerprint(section_ids, per_section, browser_demos, spec)
            previous = self._reusable(prefix, fp, section_ids)
            if previous is not None:
                logger.info("%s/%s: clean demo recording already exists; reused", slug, lesson_id)
                return DemoResult(shotlist=previous, reused=True)

        self._clear(prefix)
        keys: list[str] = []
        cost_before = self._llm_cost()

        # One sandbox session for the whole lesson: setup once, then every section's
        # commands in script order (later sections may use what earlier ones created).
        terminal: TerminalRecording | None = None
        outcome = _TerminalOutcome(recorded=list(commands))
        script_updated = False
        final_per_section = [list(c) for c in per_section]
        section_casts: list[str | None] = [None] * len(sections)
        section_captures: list[list[Any]] = [[] for _ in sections]
        if commands and spec is not None:
            outcome = await self._terminal_demo(slug, lesson_id, title, commands, spec, warnings)
            terminal = outcome.terminal
            reasons += outcome.reasons
            if terminal is not None:
                keys.append(self.storage.save(f"{prefix}/{TERMINAL_FILE}", terminal.cast.encode("utf-8")))
                if multi:
                    for i, (cast, caps) in enumerate(split_recording(terminal, [len(c) for c in per_section])):
                        section_captures[i] = caps
                        if cast is not None:
                            name = f"{section_ids[i]}.cast"
                            keys.append(self.storage.save(f"{prefix}/{name}", cast.encode("utf-8")))
                            section_casts[i] = name
                else:
                    section_captures[0] = list(terminal.commands)
                    section_casts[0] = TERMINAL_FILE
                if outcome.recorded != commands:
                    subs = outcome.plan.substitutions if outcome.plan else {}
                    pos = 0
                    for i, cmds in enumerate(per_section):
                        recorded = outcome.recorded[pos : pos + len(cmds)]
                        pos += len(cmds)
                        updated, notes = self._update_script(
                            slug, lesson_id, section_ids[i], dict(zip(cmds, recorded)), subs, warnings
                        )
                        reasons += notes
                        if updated:
                            final_per_section[i] = list(recorded)
                            script_updated = True

        browsers: list[tuple[BrowserRecording | None, str, str]] = []  # (recording, video name, screenshot prefix)
        n_browser = sum(1 for b in browser_demos if b is not None)
        for i, browser_demo in enumerate(browser_demos):
            if browser_demo is None:
                browsers.append((None, "", ""))
                continue
            video_name = VIDEO_FILE if n_browser == 1 else f"{section_ids[i]}.webm"
            shot_prefix = "" if n_browser == 1 else f"{section_ids[i]}-"
            browser, browser_keys, error = await self._record_browser(
                browser_demo, prefix, video_name=video_name, screenshot_prefix=shot_prefix
            )
            keys += browser_keys
            if browser is not None:
                reasons += browser.review_reasons
                warnings += browser.warnings
            else:
                where = f" ({section_ids[i]})" if multi else ""
                reasons.append(f"browser demo{where} not recorded: {error}")
            browsers.append((browser, video_name, shot_prefix))

        if not commands and n_browser == 0:
            reasons.append("screen_capture demo, but the script has no terminal commands or usable URLs; nothing recorded")
        for i, cmds in enumerate(per_section):
            if multi and not cmds and browser_demos[i] is None:
                reasons.append(f"{section_ids[i]}: screen_capture section without terminal commands or usable URLs")

        recorded_per_section: list[list[str]] = []
        pos = 0
        for cmds in per_section:
            recorded_per_section.append([redact(c) for c in outcome.recorded[pos : pos + len(cmds)]])
            pos += len(cmds)
        records = [
            DemoSectionRecord(
                section_id=section_ids[i],
                demo_id=(sec.get("attrs") or {}).get("demo_id"),
                concept=str((sec.get("attrs") or {}).get("concept") or ""),
                start_seconds=float(sec.get("start_seconds") or 0.0),
                end_seconds=float(sec.get("end_seconds") or 0.0),
                commands=recorded_per_section[i],
                cast=section_casts[i] if terminal is not None else None,
                browser_video=(
                    browsers[i][1] if browsers[i][0] is not None and browsers[i][0].video is not None else None
                ),
            )
            for i, sec in enumerate(sections)
        ]
        first_browser = next((b for b in browsers if b[0] is not None and b[0].video is not None), None)
        plan = outcome.plan
        shotlist = ShotList(
            course_slug=slug,
            lesson_id=lesson_id,
            lesson_title=title,
            section_id=section_id,
            section_start_seconds=float(section.get("start_seconds") or 0.0),
            section_end_seconds=float(section.get("end_seconds") or 0.0),
            environment=spec.environment if spec is not None else None,
            sandbox_spec=spec_source,
            terminal=TERMINAL_FILE if terminal is not None else None,
            browser_video=first_browser[1] if first_browser is not None else None,
            screenshots=[
                f"{SCREENSHOT_DIR}/{shot_prefix}{p.name}"
                for b, _, shot_prefix in browsers if b is not None for p in b.screenshots
            ],
            shots=self.section_shots(
                [
                    (section_ids[i], section_casts[i] if terminal is not None else None, section_captures[i],
                     browsers[i][0], browsers[i][1], browsers[i][2])
                    for i in range(len(sections))
                ]
            ),
            review_required=bool(reasons),
            review_reasons=list(dict.fromkeys(reasons)),
            warnings=list(dict.fromkeys(warnings)),
            script_commands=list(commands),
            recorded_commands=list(outcome.recorded),
            substitutions=dict(plan.substitutions) if plan else {},
            script_updated=script_updated,
            setup_source=outcome.plan_source,
            setup_commands=[redact(c) for c in plan.setup_commands] if plan else [],
            teardown_commands=[redact(c) for c in plan.teardown_commands] if plan else [],
            setup_files=sorted(plan.starter_files) if plan else [],
            needs_network=outcome.needs_network,
            attempts=outcome.attempts,
            fingerprint=self._lesson_fingerprint(section_ids, final_per_section, browser_demos, spec),
            sections=records,
        )
        keys.append(self.storage.save(f"{prefix}/{SHOTLIST_FILE}", (shotlist.to_json() + "\n").encode("utf-8")))
        if reasons:
            logger.warning("%s/%s demo flagged for review: %s", slug, lesson_id, "; ".join(reasons))
        return DemoResult(
            shotlist=shotlist, keys=keys, terminal=terminal,
            browser=next((b for b, _, _ in browsers if b is not None), None),
            llm_cost_usd=self._llm_cost() - cost_before,
        )

    # ------------------------------------------------------- terminal demo

    async def _terminal_demo(
        self, slug: str, lesson_id: str, title: str, commands: list[str], spec: SandboxSpec, warnings: list[str]
    ) -> _TerminalOutcome:
        """Setup plan (cache / LLM), egress check, record, and retry once with the failure output."""
        out = _TerminalOutcome(recorded=list(commands))
        network = self.network_enabled
        # A dind sandbox that policy refuses is reported by the manager itself (first reason).
        dind_blocked = spec.requires_dind and not self._config.allow_dind
        prone = setup_reasons(commands, [f.path for f in spec.starter_files])
        plan, source = self._cached_plan(slug, lesson_id, spec, commands, warnings)

        # The on-camera commands alone need egress that is off: no LLM call, no sandbox.
        if not network and not dind_blocked:
            need = egress_reasons(commands, _files(spec, plan))
            if need:
                out.plan, out.plan_source = plan, source
                out.needs_network = need
                out.reasons.append(_network_reason(need))
                out.reasons += _placeholder_reasons(commands, plan)
                return out

        if plan is None and prone and self.planner is not None:
            plan = await self._derive(slug, lesson_id, title, commands, spec, prone, network, warnings, None)
            source = "llm" if plan is not None else "none"

        for attempt in range(1, MAX_ATTEMPTS + 1):
            recorded = [apply_substitutions(c, plan.substitutions) for c in commands] if plan else list(commands)
            setup = plan.setup_commands if plan else []  # the derived plan (retry context)
            # Built-in tool shims (e.g. curl on busybox images) do not depend on the LLM.
            run_plan = with_builtin_shims(plan, recorded, spec.image, warnings)
            run_setup = run_plan.setup_commands if run_plan else []
            record = DemoAttempt(
                attempt=attempt, setup_source=source, setup_commands=[redact(c) for c in run_setup],
                recorded_commands=[redact(c) for c in recorded],
            )
            out.attempts.append(record)
            if out.terminal is None:  # otherwise keep describing the recording that exists
                out.plan, out.plan_source, out.recorded = run_plan, source, recorded
            # Reasons of the recording kept so far (replaced when this attempt records).
            out.reasons = list(out.terminal.review_reasons) if out.terminal is not None else []
            failure: str | None = None
            plan_ok: bool | None = None  # verdict on the derived plan (None: not the plan's fault)

            leftover = _placeholder_reasons(recorded, plan)
            need = egress_reasons([*run_setup, *recorded], _files(spec, run_plan))
            out.needs_network = need
            if leftover:
                out.reasons += leftover
                failure = "; ".join(leftover) + ". Give a substitution for every placeholder."
                plan_ok = False
            elif need and not network and not dind_blocked:
                out.reasons.append(_network_reason(need))
                record.failure = out.reasons[-1]
                break  # another plan cannot add network
            else:
                try:
                    run_spec = _run_spec(spec, run_plan, allow_egress=bool(need))
                except ValueError as exc:
                    run = _Run(error=f"setup files rejected: {_first_error(exc) if isinstance(exc, ValidationError) else exc}")
                else:
                    run = await asyncio.to_thread(self._record_terminal, run_spec, run_plan, recorded, title, warnings)
                record.setup = run.setup
                if run.terminal is not None:
                    out.terminal = run.terminal
                    out.plan, out.plan_source, out.recorded = run_plan, source, recorded
                    out.reasons = list(run.terminal.review_reasons)
                    record.recorded = True
                    record.ok = not run.terminal.failed
                    plan_ok = record.ok
                    if run.terminal.failed:
                        failure = _failure_context(run.terminal)
                elif run.setup_failure is not None:
                    first_line = run.setup_failure.split("\n", 1)[0]
                    out.reasons.append(f"off-camera {first_line}; this attempt was not recorded")
                    failure = run.setup_failure
                    plan_ok = False
                else:
                    out.reasons.append(f"terminal demo not recorded: {run.error}")
                    if need and not network:
                        out.reasons.append(_network_reason(need))
                    record.failure = run.error
                    break  # the sandbox itself failed (policy, Docker): a new plan does not help

            record.failure = failure
            if plan is not None and plan_ok is not None:
                self._mark_cached_plan(slug, lesson_id, plan, ok=plan_ok)
            if failure is None or attempt == MAX_ATTEMPTS or self.planner is None:
                break
            context = failure
            if setup:
                context += "\nSetup used in that attempt:\n" + "\n".join(setup)
            retry = await self._derive(slug, lesson_id, title, commands, spec, prone or [failure], network,
                                       warnings, context)
            if retry is None:
                break
            plan, source = retry, "llm_retry"
        return out

    async def _derive(
        self,
        slug: str,
        lesson_id: str,
        title: str,
        commands: Sequence[str],
        spec: SandboxSpec,
        reasons: Sequence[str],
        network: bool,
        warnings: list[str],
        failure: str | None,
    ) -> DemoSetupPlan | None:
        """One LLM call; the validated plan is cached. None (with a warning) when unavailable or unsafe."""
        assert self.planner is not None
        try:
            plan = await self.planner.derive(
                lesson_id=lesson_id, title=title, commands=commands, spec=spec, reasons=reasons,
                network_enabled=network, warnings=warnings, failure=failure,
            )
        except SetupRejected as exc:
            warnings.append(redact(f"demo setup rejected: {exc}")[:500])
            return None
        except (LLMConfigError, LLMAccountError):
            # No key / no credit: never a silent "no setup" (the dependent commands would then fail
            # or be skipped). Same rule as the Visual_Planner's _FATAL errors.
            raise
        except LLMError as exc:
            warnings.append(redact(f"demo setup unavailable ({type(exc).__name__}): {exc}")[:500])
            return None
        cache = DemoSetupCache(
            lesson_id=lesson_id,
            spec_key=_spec_key(spec),
            commands=list(commands),
            recorded_commands=[apply_substitutions(c, plan.substitutions) for c in commands],
            source="llm_retry" if failure else "llm",
            plan=plan,
        )
        self.storage.save(f"{demo_prefix(slug, lesson_id)}/{SETUP_FILE}", (cache.to_json() + "\n").encode("utf-8"))
        return plan

    def _cached_plan(
        self, slug: str, lesson_id: str, spec: SandboxSpec, commands: Sequence[str], warnings: list[str]
    ) -> tuple[DemoSetupPlan | None, SetupSource]:
        key = f"{demo_prefix(slug, lesson_id)}/{SETUP_FILE}"
        if not self.storage.exists(key):
            return None, "none"
        try:
            cache = DemoSetupCache.from_json(self.storage.read_bytes(key))
        except (ValidationError, ValueError) as exc:
            warnings.append(f"cached demo setup {key} unreadable, ignored: {exc}"[:300])
            return None, "none"
        if cache.schema_version != CACHE_SCHEMA_VERSION:
            return None, "none"  # made under older sandbox assumptions (e.g. no shared dind netns)
        if cache.last_ok is False:
            warnings.append(f"cached demo setup {key} failed on its last attempt; deriving a new one")
            return None, "none"
        current = list(commands)
        if cache.spec_key != _spec_key(spec) or current not in (cache.commands, cache.recorded_commands):
            return None, "none"  # commands or sandbox changed since the plan was made
        return cache.plan, "cache"

    def _mark_cached_plan(self, slug: str, lesson_id: str, plan: DemoSetupPlan, *, ok: bool) -> None:
        """Record whether the cached plan's last attempt worked (a failed plan is not reused)."""
        key = f"{demo_prefix(slug, lesson_id)}/{SETUP_FILE}"
        if not self.storage.exists(key):
            return
        try:
            cache = DemoSetupCache.from_json(self.storage.read_bytes(key))
        except (ValidationError, ValueError):
            return
        if cache.plan != plan or cache.last_ok is ok:
            return
        updated = cache.model_copy(update={"last_ok": ok})
        self.storage.save(key, (updated.to_json() + "\n").encode("utf-8"))

    def _reusable(self, prefix: str, fingerprint: str, section_ids: Sequence[str] = ()) -> ShotList | None:
        """The stored shot list when it is clean and was made for the same input (and sections)."""
        key = f"{prefix}/{SHOTLIST_FILE}"
        if not self.storage.exists(key):
            return None
        try:
            previous = ShotList.from_json(self.storage.read_bytes(key))
        except (ValidationError, ValueError):
            return None
        if previous.review_required or not previous.fingerprint or previous.fingerprint != fingerprint:
            return None
        if section_ids and previous.section_ids != list(section_ids):
            return None  # same commands, but the shots now belong to other script sections
        media = [previous.terminal, previous.browser_video, *previous.screenshots]
        media += [n for s in previous.sections for n in (s.cast, s.browser_video)]
        for name in media:
            if name and not self.storage.exists(f"{prefix}/{name}"):
                return None
        return previous

    @staticmethod
    def _fingerprint(commands: Sequence[str], browser: BrowserDemo | None, spec: SandboxSpec | None) -> str:
        payload = {
            "commands": list(commands),
            "browser": browser.model_dump(mode="json") if browser is not None else None,
            "spec": _spec_key(spec) if spec is not None else None,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    @classmethod
    def _lesson_fingerprint(
        cls,
        section_ids: Sequence[str],
        per_section: Sequence[Sequence[str]],
        browsers: Sequence[BrowserDemo | None],
        spec: SandboxSpec | None,
    ) -> str:
        """Recording inputs of every screen_capture section (one section: the original fingerprint,
        so recordings made before multi-section demos stay reusable). Pacing / zoom / styling are
        render-time and never part of it."""
        if len(section_ids) == 1:
            return cls._fingerprint(per_section[0], browsers[0], spec)
        payload = {
            "sections": [
                {"id": sid, "commands": list(cmds), "browser": b.model_dump(mode="json") if b is not None else None}
                for sid, cmds, b in zip(section_ids, per_section, browsers, strict=True)
            ],
            "spec": _spec_key(spec) if spec is not None else None,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    def _llm_cost(self) -> Decimal:
        usage = getattr(self.llm, "usage", None)
        return Decimal(str(getattr(usage, "cost_usd", 0) or 0))

    # ------------------------------------------------------- script update

    def _update_script(
        self,
        slug: str,
        lesson_id: str,
        section_id: str,
        changes: Mapping[str, str],
        substitutions: Mapping[str, str],
        warnings: list[str],
    ) -> tuple[bool, list[str]]:
        """Write substituted commands into ``scripts/<lesson_id>.json`` (+ ``.md``).

        Returns ``(updated, review notes)``; notes explain why script and recording may differ.
        """
        changes = {old: new for old, new in changes.items() if old != new}
        if not changes:
            return False, []
        listed = ", ".join(f"`{o}` -> `{n}`" for o, n in changes.items())
        md_key, json_key = script_keys(slug, lesson_id)
        try:
            data = json.loads(self.storage.read_bytes(json_key))
        except (FileNotFoundError, ValueError) as exc:
            return False, [f"lesson script {json_key} could not be updated ({type(exc).__name__}); "
                           f"recording uses {listed}"]
        section = next(
            (s for s in (data.get("sections") or []) if isinstance(s, dict) and s.get("id") == section_id), None
        ) if isinstance(data, dict) else None
        if section is None:
            return False, [f"demo section {section_id} not found in {json_key}; recording uses {listed}"]

        found: set[str] = set()
        for sample in section.get("samples") or []:
            if not isinstance(sample, dict) or sample.get("kind") != "terminal":
                continue
            cmds = sample.get("commands")
            if isinstance(cmds, list):
                new_cmds = []
                for c in cmds:
                    key = str(c).strip()
                    if key in changes:
                        found.add(key)
                        new_cmds.append(changes[key])
                    else:
                        new_cmds.append(c)
                sample["commands"] = new_cmds
            code = sample.get("code")
            if isinstance(code, str):
                lines = []
                for line in code.split("\n"):
                    stripped = line.strip()
                    body = stripped[2:].strip() if stripped.startswith("$ ") else stripped
                    if body in changes:
                        found.add(body)
                        line = line.replace(body, changes[body], 1)
                    lines.append(line)
                sample["code"] = "\n".join(lines)
        missing = [o for o in changes if o not in found]
        if missing:
            return False, [f"lesson script {json_key} not updated: command(s) {missing} not found in the demo "
                           f"samples; recording uses {listed}"]
        self.storage.save(json_key, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))

        notes: list[str] = []
        if self.storage.exists(md_key):
            text = self.storage.read_bytes(md_key).decode("utf-8", errors="replace")
            md_missing = [o for o in changes if o not in text]
            for old, new in changes.items():
                text = text.replace(old, new)
            self.storage.save(md_key, text.encode("utf-8"))
            if md_missing:
                notes.append(f"lesson script {md_key} not fully updated: {md_missing} not found; "
                             f"recording uses {listed}")
        narration = str(section.get("narration") or "")
        spoken = [k for k in substitutions if re.search(r"(?<![A-Za-z0-9_-])" + re.escape(k) + r"(?![A-Za-z0-9_-])", narration)]
        if spoken:
            warnings.append(f"demo narration mentions placeholder(s) {spoken}; the commands now use "
                            f"{[substitutions[k] for k in spoken]}")
        warnings.append(f"lesson script commands updated to match the recording: {listed}")
        return True, notes

    # ------------------------------------------------------------- steps

    def load_script(
        self, slug: str, lesson_id: str, script: LessonScriptDocument | Mapping[str, Any] | None
    ) -> dict[str, Any]:
        if isinstance(script, LessonScriptDocument):
            return script.to_dict()
        if isinstance(script, Mapping):
            return dict(script)
        key = script_keys(slug, lesson_id)[1]
        try:
            data = json.loads(self.storage.read_bytes(key))
        except FileNotFoundError as exc:
            raise DemoEngineerError(
                f"no lesson script at {key}; run `python -m ddi_ai.agents.scriptwriter --latest {slug} "
                f"--lesson {lesson_id}` first"
            ) from exc
        except ValueError as exc:
            raise DemoEngineerError(f"unreadable lesson script {key}: {exc}") from exc
        if not isinstance(data, dict):
            raise DemoEngineerError(f"lesson script {key} is not a JSON object")
        return data

    def load_spec(
        self, slug: str, lesson_id: str, title: str, commands: Sequence[str], warnings: list[str]
    ) -> tuple[SandboxSpec, SpecSource]:
        key = sandbox_spec_key(slug, lesson_id)
        if self.storage.exists(key):
            try:
                return SandboxSpec.from_json(self.storage.read_bytes(key)), "saved"
            except (ValidationError, ValueError) as exc:
                warnings.append(f"saved sandbox spec {key} unusable, using a minimal one: {exc}"[:300])
        return minimal_spec(lesson_id, title, commands), "minimal"

    def load_install_spec(self, slug: str, lesson_id: str) -> InstallSandboxSpec | None:
        """The lesson's install sandbox spec (Sandbox_Builder, install lessons only); None for other lessons.

        An unreadable spec still marks an install lesson: it is returned as blocked, never ignored.
        """
        key = install_spec_key(slug, lesson_id)
        if not self.storage.exists(key):
            return None
        try:
            return InstallSandboxSpec.from_json(self.storage.read_bytes(key))
        except (ValidationError, ValueError) as exc:
            return InstallSandboxSpec(
                lesson_id=lesson_id, title=lesson_id,
                blocked_reason=f"install lesson blocked: install sandbox spec {key} unreadable ({exc})"[:300],
            )  # fmt: skip

    def _record_terminal(
        self,
        spec: SandboxSpec,
        plan: DemoSetupPlan | None,
        commands: Sequence[str],
        title: str,
        warnings: list[str],
    ) -> _Run:
        """Fresh sandbox: off-camera setup, record, teardown commands; always torn down (worker thread)."""
        manager: SandboxManager | None = None
        handle = None
        run = _Run()
        try:
            manager = self.manager  # builds a DockerBackend on first use; may fail without Docker
            handle = manager.create_sandbox(spec, student_id=DEMO_STUDENT)
            for n, command in enumerate(plan.setup_commands if plan else [], 1):
                result = manager.exec(handle, command, timeout=self.setup_timeout)
                step = SetupStep(
                    command=redact(command),
                    exit_code=result.exit_code,
                    timed_out=bool(result.timed_out),
                    duration_seconds=round(max(0.0, float(result.duration_seconds)), 3),
                    output_tail=_tail(redact((result.stdout or "") + (result.stderr or ""))),
                )
                run.setup.append(step)
                if not step.ok:
                    detail = "timed out" if step.timed_out else f"exit code {step.exit_code}"
                    run.setup_failure = (
                        f"setup command {n} `{step.command}` failed ({detail}):\n{step.output_tail}".rstrip()
                    )
                    return run
            executor = DemoExecutor(
                manager, command_timeout=self.command_timeout, max_wait_seconds=self.max_wait_seconds,
                product_name=self.product_name,
            )
            run.terminal = executor.record(handle, commands, title=title)
            for command in plan.teardown_commands if plan else []:
                try:
                    result = manager.exec(handle, command, timeout=self.setup_timeout)
                except (SandboxBackendError, ValueError) as exc:
                    warnings.append(redact(f"teardown command `{command}` failed: {exc}")[:300])
                    continue
                if result.exit_code != 0:
                    warnings.append(redact(f"teardown command `{command}` exited {result.exit_code}")[:300])
            return run
        except (SandboxError, SandboxBackendError, DemoExecutionError, ValueError) as exc:
            run.error = redact(f"{type(exc).__name__}: {exc}")[:500]
            return run
        finally:
            if manager is not None and handle is not None:
                manager.teardown_sandbox(handle)

    async def _record_browser(
        self, demo: BrowserDemo, prefix: str, *, video_name: str = VIDEO_FILE, screenshot_prefix: str = ""
    ) -> tuple[BrowserRecording | None, list[str], str | None]:
        runner = self.browser_runner or PlaywrightBrowserRunner()
        keys: list[str] = []
        with tempfile.TemporaryDirectory(prefix="ddi-demo-") as tmp:
            try:
                recording = await runner.run(demo, tmp)
            except BrowserDemoError as exc:
                return None, keys, str(exc)[:500]
            if recording.video is not None and recording.video.is_file():
                keys.append(self.storage.save(f"{prefix}/{video_name}", recording.video.read_bytes()))
            else:
                recording.video = None
            for path in recording.screenshots:
                name = f"{screenshot_prefix}{path.name}"
                keys.append(self.storage.save(f"{prefix}/{SCREENSHOT_DIR}/{name}", path.read_bytes()))
        return recording, keys, None

    def _clear(self, prefix: str) -> None:
        """Remove the lesson's old recordings (the cached setup plan is kept)."""
        for key in self.storage.list(prefix):
            if key.startswith(prefix + "/") and key != f"{prefix}/{SETUP_FILE}":
                self.storage.delete(key)

    @staticmethod
    def shots(
        section_id: str, terminal: TerminalRecording | None, browser: BrowserRecording | None
    ) -> list[DemoShot]:
        """Shots of a single-section lesson (``terminal.cast`` / ``browser.webm``)."""
        return DemoEngineer.section_shots(
            [(section_id, TERMINAL_FILE, list(terminal.commands) if terminal else [], browser, VIDEO_FILE, "")]
        )

    @staticmethod
    def section_shots(
        groups: Sequence[tuple[str, str | None, Sequence[Any], BrowserRecording | None, str, str]],
    ) -> list[DemoShot]:
        """Shots in playback order: per section its terminal commands, then its browser steps.

        ``groups``: ``(section_id, cast file, command captures (cast times in that file),
        browser recording, browser video name, screenshot name prefix)``.
        """
        shots: list[DemoShot] = []
        for section_id, cast, captures, browser, video_name, shot_prefix in groups:
            if cast is not None:
                for c in captures:
                    shots.append(
                        DemoShot(
                            id=f"demo_{len(shots) + 1:02d}",
                            order=len(shots) + 1,
                            kind="terminal",
                            source=cast,
                            section_id=section_id,
                            label=c.command,
                            media_start_seconds=c.cast_start,
                            media_end_seconds=c.cast_end,
                            status=c.status,
                            failed=c.failed or c.skipped,
                            exit_code=c.exit_code,
                            error=c.error,
                        )
                    )
            if browser is not None:
                source = video_name if browser.video is not None else None
                for s in browser.steps:
                    bbox = getattr(s, "bbox", None)
                    shots.append(
                        DemoShot(
                            id=f"demo_{len(shots) + 1:02d}",
                            order=len(shots) + 1,
                            kind="browser",
                            source=source,
                            section_id=section_id,
                            label=s.label,
                            media_start_seconds=s.start_seconds,
                            media_end_seconds=max(s.start_seconds, s.end_seconds),
                            status="ok" if s.ok else "failed",
                            failed=not s.ok,
                            error=s.error,
                            screenshot=f"{SCREENSHOT_DIR}/{shot_prefix}{s.screenshot}" if s.screenshot else None,
                            bbox=[float(v) for v in bbox] if bbox else None,
                        )
                    )
        return shots


# ================================================================ CLI


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record the real screen demo of one lesson.")
    parser.add_argument("--slug", required=True, help="course slug (courses/<slug>/scripts/<lesson>.json)")
    parser.add_argument("--lesson", required=True, help="lesson id, e.g. s01e01")
    parser.add_argument("--profile", choices=["dev", "test", "prod"], default=None)
    parser.add_argument("--no-browser", action="store_true", help="skip browser demos")
    parser.add_argument("--allow-domain", action="append", default=[], help="allowed browser domain (repeatable)")
    parser.add_argument("--no-llm", action="store_true", help="do not derive off-camera setup (cached plans still apply)")
    parser.add_argument("--force", action="store_true", help="record again even when a clean recording exists")
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    from ddi_ai.config.loader import load_config
    from ddi_ai.storage.files import get_storage

    try:
        config = load_config(args.profile)
        engineer = DemoEngineer(
            get_storage(),
            sandbox_config=config.sandbox,
            enable_browser=not args.no_browser,
            allow_domains=args.allow_domain,
            llm=None if args.no_llm else LLMClient(config),
        )
        result = asyncio.run(engineer.build(args.slug, args.lesson, force=args.force))
    except (DemoEngineerError, SandboxError, SandboxBackendError, ValidationError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if result is None:
        print(f"{args.lesson}: no screen_capture demo; nothing recorded")
        return 0
    sl = result.shotlist
    if result.reused:
        print(f"{sl.lesson_id}: clean recording already exists; reused (pass --force to record again)")
        return 0
    if sl.setup_commands:
        print(f"off-camera setup ({sl.setup_source}): " + " && ".join(sl.setup_commands))
    print(f"{len(sl.shots)} shot(s) for {sl.lesson_id} ({sl.section_id}) in {len(sl.attempts) or 1} attempt(s); files:")
    for key in result.keys:
        print(f"  {key}")
    if sl.review_required:
        print("REVIEW REQUIRED:")
        for reason in sl.review_reasons:
            print(f"  - {reason}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "SETUP_FILE",
    "DemoAttempt",
    "DemoEngineer",
    "DemoEngineerError",
    "DemoResult",
    "DemoSectionRecord",
    "DemoSetupCache",
    "DemoShot",
    "SetupStep",
    "ShotList",
    "browser_demo_for",
    "demo_commands",
    "demo_prefix",
    "demo_section",
    "demo_urls",
    "infer_demo_environment",
    "minimal_spec",
    "screen_capture_section",
    "screen_capture_sections",
]
