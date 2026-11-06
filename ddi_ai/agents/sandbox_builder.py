"""Sandbox Builder sub-agent (task 16.3; Req 5.5, 16.2, 16.10, 16.12, 16.15).

Turns one lesson's :class:`~ddi_ai.models.course.PracticePlan` plus its script
(task 9.2 ``script.json``: sections with code/terminal samples) into a
validated :class:`~ddi_ai.sandbox.models.SandboxSpec`:

1. **Scope.** Only sandbox-style practice gets a sandbox: ``terminal_sandbox``,
   ``code_sandbox``, ``spreadsheet_task`` and ``document_task`` (see
   :data:`BUILDABLE_MODALITIES`). Everything else (``case_analysis``,
   ``scenario_chat``, ``quiz_only``, simulations, ...) returns ``None``; those
   are handled by assessments / interactive widgets.
2. **Environment.** :func:`infer_environment` suggests one of the starter
   environments (docker, python, node, linux-shell, git, sql, spreadsheet,
   documents) from the modality, lesson text and sample languages.
3. **Draft.** One ``complete_json`` call returns a :class:`SandboxDraft`
   (lenient strings). It is converted in code, and rejected as a whole when:
   the image is not on the environment's allow-list; a validator has no
   ``#!/bin/sh`` / ``#!/bin/bash`` shebang (or bash on an image without it),
   is destructive (``rm -rf /``, the Docker socket, ...), makes network calls
   without egress, or does not print the JSON result; the reference solution
   fails the same safety checks; or the spec does not validate.
   Egress is kept only when ``sandbox.network_enabled`` is true; resources and
   TTL are clamped to the ``sandbox`` config.
4. **Fallback.** A rejected draft or a failed LLM call (except budget / config
   errors, which propagate) gives a deterministic spec from
   ``ddi_ai/sandbox/templates/<env>/`` and ``ddi_ai/sandbox/validators/<env>.sh``,
   marked ``source="fallback"`` with a review note.
5. **Save.** With ``storage`` and ``slug`` the spec is written to
   ``courses/<slug>/sandboxes/<lesson_id>.json``.
6. **Install lessons** (``demo.sandbox_kind == "install"``, :func:`install_sandbox_spec`, written
   by the sandboxes stage): an :class:`InstallSandboxSpec` at
   ``sandboxes/<lesson_id>.install.json`` (no LLM call): a clean
   ``ubuntu:24.04`` base image without the tool, egress limited to
   ``sandbox.install_egress_allowlist``, the planned setup steps, the official sources the
   script cites, verification commands, and the steps no Linux sandbox can record (listed
   in QA as "not recorded"). With an empty allow-list, egress off, or no
   install-capable runner (today: :data:`INSTALL_RUNNER_AVAILABLE` is False), the spec is
   ``blocked`` with a named reason; nothing is recorded in a sandbox that already has the tool.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from ddi_ai.agents.base import SubAgent
from ddi_ai.cache.reuse import fingerprint, forget, remember, reusable_outputs, route_model
from ddi_ai.config.schema import SandboxSection
from ddi_ai.llm.client import LLMClient
from ddi_ai.llm.errors import BudgetExceededError, LLMAccountError, LLMConfigError, LLMError
from ddi_ai.models.base import DomainModel
from ddi_ai.models.course import Lesson
from ddi_ai.sandbox.models import (
    DEFAULT_IMAGE,
    ENVIRONMENTS,
    IMAGE_ALLOW_LIST,
    IMAGES_WITH_BASH,
    MAX_TTL_MINUTES,
    MIN_TTL_MINUTES,
    SandboxResources,
    SandboxSpec,
    SandboxTask,
    StarterFile,
    ValidatorScript,
)
from ddi_ai.sandbox.starter import load_reference_solution, load_starter_files, load_validator
from ddi_ai.sandbox.validation import lint_script
from ddi_ai.storage.files import FileStorage
from ddi_ai.visuals.demo_share import NOT_RECORDED_LABEL

logger = logging.getLogger(__name__)

BUILDABLE_MODALITIES = frozenset({"terminal_sandbox", "code_sandbox", "spreadsheet_task", "document_task"})
SANDBOXES_DIR = "sandboxes"
INSTALL_SPEC_SUFFIX = ".install.json"
# Clean base image of an install sandbox: pinned tag, the tool being installed is NOT in it.
INSTALL_BASE_IMAGE = "ubuntu:24.04"
# True once the sandbox manager can run an install sandbox: root inside the container with a
# writable root filesystem (apt/dpkg) and egress filtered to the allow-list. It cannot today:
# learner containers run as uid 1000 with a read-only root filesystem, every capability dropped,
# and egress is all-or-nothing (network_enabled). Install lessons are therefore blocked with a
# named reason instead of being recorded in a sandbox where the tool is already installed.
INSTALL_RUNNER_AVAILABLE = False
# Install steps a Linux sandbox cannot record (desktop installers on other operating systems).
_UNRECORDABLE_STEP = re.compile(
    r"\b(windows|macos|mac\s*os|os\s*x|mac|desktop|\.exe|\.dmg|\.msi|winget|chocolatey|homebrew|brew|wsl)\b", re.I
)
REUSE_STAGE = "sandboxes"  # ddi_ai.cache.reuse record folder
MAX_SAMPLES = 12
MAX_SAMPLE_CHARS = 1500
FALLBACK_NOTE = "generic template exercise (LLM draft unavailable); review that it matches the lesson"

_MODALITY_ENV = {"spreadsheet_task": "spreadsheet", "document_task": "documents"}
_MODALITY_DEFAULT_ENV = {"terminal_sandbox": "linux-shell", "code_sandbox": "python"}
# Keyword rules in priority order (docker lessons mention shells, git lessons mention files, ...).
_ENV_KEYWORDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("docker", re.compile(r"\b(docker|dockerfile|containers?|container image|docker hub)\b", re.I)),
    ("git", re.compile(r"\b(git|github|gitlab)\b", re.I)),
    ("sql", re.compile(r"\b(sql|sqlite|postgres(ql)?|mysql)\b", re.I)),
    ("node", re.compile(r"\b(node(\.js)?|javascript|npm|typescript)\b", re.I)),
    ("python", re.compile(r"\b(python|pip|pytest|pandas)\b", re.I)),
    ("linux-shell", re.compile(r"\b(bash|shell|linux|grep|awk|sed|command line)\b", re.I)),
)
_LANGUAGE_ENV = {
    "dockerfile": "docker", "docker": "docker",
    "sql": "sql", "sqlite": "sql",
    "python": "python", "py": "python",
    "javascript": "node", "js": "node", "node": "node", "typescript": "node", "ts": "node",
    "bash": "linux-shell", "sh": "linux-shell", "shell": "linux-shell", "console": "linux-shell",
}

# Deterministic fallback tasks per environment (match templates/<env>/README.md).
_FALLBACK_TASKS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "docker": (
        "Build and push an image",
        "Build the image in /workspace as registry:5000/hello:1 and push it to the sandbox registry.",
        ("Run docker info first.", "docker build -t registry:5000/hello:1 .", "docker push registry:5000/hello:1"),
    ),
    "python": (
        "Implement word_count",
        "Implement word_count(text) in word_count.py so the tests in test_word_count.py pass.",
        ("text.lower().split() gives the words.", "collections.Counter counts them."),
    ),
    "node": (
        "Implement slugify",
        "Implement slugify(text) in slugify.js so node --test passes.",
        ("toLowerCase() first.", "replace(/[^a-z0-9]+/g, '-') then trim the dashes."),
    ),
    "linux-shell": (
        "Count errors in a log",
        "Write the number of ERROR lines in logs/app.log to reports/error_count.txt and create an "
        "executable count_errors.sh that prints it.",
        ("grep -c ERROR logs/app.log", "chmod +x count_errors.sh"),
    ),
    "git": (
        "Commit on a branch",
        "Initialise a repository, commit notes.txt, then commit greeting.txt on a branch named feature.",
        ("git init, git add, git commit", "git switch -c feature"),
    ),
    "sql": (
        "Query a SQLite database",
        "Create shop.db from seed.sql, add the product Desk (120) and create the view expensive_products.",
        ("python3 run_sql.py shop.db seed.sql", "CREATE VIEW expensive_products AS SELECT name, price ..."),
    ),
    "spreadsheet": (
        "Summarise expenses",
        "Create summary.csv with the total per category from expenses.csv (header category,total).",
        ("There are four categories.", "SUMIF or a pivot table gives the totals."),
    ),
    "documents": (
        "Write a memo",
        "Fill in memo_template.md as memo.md: five headings, no TODO left, at least 120 words.",
        ("Lead with the recommendation.",),
    ),
}


class DraftRejected(ValueError):
    """The model's sandbox draft failed validation; the reasons are in ``args[0]``."""


# ------------------------------------------------------- LLM-facing draft
# Lenient on purpose: checked when converted, a bad draft falls back as a whole.


class StarterFileDraft(BaseModel):
    path: str
    content: str = ""
    executable: bool = False


class TaskDraft(BaseModel):
    id: str
    title: str = ""
    instruction: str
    hints: list[str] = Field(default_factory=list)
    validator_id: str


class ValidatorDraft(BaseModel):
    id: str
    filename: str | None = None
    content: str
    timeout_seconds: int = 30


class ResourcesDraft(BaseModel):
    cpus: float | None = None
    memory_mb: int | None = None
    disk_mb: int | None = None


class SandboxDraft(BaseModel):
    title: str = ""
    environment: str
    image: str
    starter_files: list[StarterFileDraft] = Field(default_factory=list)
    tasks: list[TaskDraft] = Field(default_factory=list)
    validators: list[ValidatorDraft] = Field(default_factory=list)
    reference_solution: str | None = None
    resources: ResourcesDraft = Field(default_factory=ResourcesDraft)
    ttl_minutes: int | None = None
    allow_egress: bool = False
    requires_dind: bool = False
    registry: bool = False


@dataclass
class SandboxBuildResult:
    spec: SandboxSpec
    warnings: list[str] = field(default_factory=list)
    storage_key: str | None = None
    cost_usd: Decimal = Decimal("0")
    tokens: int = 0
    reused: bool = False  # the saved spec was made from the same inputs; no LLM call

    @property
    def source(self) -> str:
        return self.spec.source


# --------------------------------------------------------------- helpers


def needs_sandbox(lesson: Lesson) -> bool:
    return lesson.practice is not None and lesson.practice.modality in BUILDABLE_MODALITIES


def sandbox_spec_key(slug: str, lesson_id: str) -> str:
    return f"courses/{slug}/{SANDBOXES_DIR}/{lesson_id}.json"


# ------------------------------------------------------------ install sandbox


def install_spec_key(slug: str, lesson_id: str) -> str:
    """``courses/<slug>/sandboxes/<lesson_id>.install.json``: the install sandbox of an install lesson."""
    return f"courses/{slug}/{SANDBOXES_DIR}/{lesson_id}{INSTALL_SPEC_SUFFIX}"


def uses_install_sandbox(lesson: Lesson) -> bool:
    """The lesson's demo records a real install in a clean install sandbox."""
    return lesson.demo.kind == "screen_capture" and getattr(lesson.demo, "sandbox_kind", None) == "install"


class InstallSandboxSpec(DomainModel):
    """How an install / setup lesson's real install is recorded (``sandbox_kind: install``).

    ``status`` is ``blocked`` with a ``blocked_reason`` whenever the install cannot be recorded
    for real; the Demo_Engineer then records nothing and the QA demo-presence gate fails the
    lesson with that reason. ``not_recorded`` are steps no Linux sandbox can show (desktop
    installers on Windows / macOS): QA lists them as "not recorded", and a demo slide that
    stands in for a missing recording is headed "(not recorded)".
    """

    schema_version: Literal[1] = 1
    lesson_id: str
    title: str
    base_image: str = INSTALL_BASE_IMAGE
    tool: str | None = None
    tool_preinstalled: Literal[False] = False
    egress_allowlist: list[str] = Field(default_factory=list)
    setup_steps: list[str] = Field(default_factory=list)  # the lesson's planned install steps
    verification_commands: list[str] = Field(default_factory=list)  # from the script's terminal samples
    sources: list[dict[str, str]] = Field(default_factory=list)  # official instructions cited by the script
    not_recorded: list[str] = Field(default_factory=list)
    status: Literal["ready", "blocked"] = "blocked"
    blocked_reason: str | None = None
    notes: list[str] = Field(default_factory=list)


def _script_mapping(script: Any) -> Mapping[str, Any]:
    if isinstance(script, (str, bytes)):
        try:
            script = json.loads(script)
        except ValueError:
            return {}
    if script is not None and not isinstance(script, Mapping) and hasattr(script, "to_dict"):
        script = script.to_dict()
    return script if isinstance(script, Mapping) else {}


def install_blocked_reason(config: SandboxSection) -> str | None:
    """Why an install sandbox cannot record now (None: it can)."""
    allow = list(config.install_egress_allowlist)
    if not allow:
        return (
            "install lesson blocked: sandbox.install_egress_allowlist is empty, so a clean install sandbox "
            "cannot download the official packages; add the official package hosts (e.g. download.docker.com, "
            "archive.ubuntu.com) to record the install"
        )
    if not config.network_enabled:
        return (
            "install lesson blocked: sandbox.network_enabled is false; the install needs egress to "
            f"{', '.join(allow)} (with host-level egress filtering to those hosts)"
        )
    if not INSTALL_RUNNER_AVAILABLE:
        return (
            "install lesson blocked: the sandbox manager cannot run an install sandbox yet (learner containers "
            "are unprivileged with a read-only root filesystem, and egress cannot be filtered per host); "
            "record the install in a VM, or add an install-capable runner with host-level egress filtering "
            f"to {', '.join(allow)}"
        )
    return None


def install_sandbox_spec(
    lesson: Lesson, script: Any, config: SandboxSection, *, tool: str | None = None
) -> InstallSandboxSpec:
    """Install sandbox spec of an install lesson (pure; see :class:`InstallSandboxSpec`)."""
    doc = _script_mapping(script)
    commands = list(dict.fromkeys(script_commands(doc)))
    sources = []
    for cite in doc.get("citations") or []:
        if isinstance(cite, Mapping) and cite.get("url"):
            sources.append({"id": str(cite.get("id") or ""), "title": str(cite.get("title") or ""),
                            "url": str(cite["url"])})  # fmt: skip
    steps = [s for s in lesson.demo.steps if s.strip()]
    not_recorded = [s for s in steps if _UNRECORDABLE_STEP.search(s)]
    notes = [f"the tool is installed during the recording; {INSTALL_BASE_IMAGE} does not include it"]
    if not sources:
        notes.append("no official install instructions are cited in the script; the steps need a cited source")
    reason = install_blocked_reason(config)
    return InstallSandboxSpec(
        lesson_id=lesson.id,
        title=lesson.title,
        tool=tool,
        egress_allowlist=list(config.install_egress_allowlist),
        setup_steps=[s for s in steps if s not in not_recorded],
        verification_commands=commands,
        sources=sources,
        not_recorded=not_recorded,
        status="blocked" if reason else "ready",
        blocked_reason=reason,
        notes=notes,
    )


def _sample(section: str, value: Any) -> dict[str, str] | None:
    if isinstance(value, Mapping):
        code, language = value.get("code"), value.get("language") or ""
    else:
        code, language = getattr(value, "code", None), getattr(value, "language", "") or ""
    if not isinstance(code, str) or not code.strip():
        return None
    return {"section": section, "language": str(language).lower(), "code": code[:MAX_SAMPLE_CHARS]}


def script_samples(script: Any) -> list[dict[str, str]]:
    """Code / terminal samples from a lesson script.

    Accepts ``None``, a ``script.json`` mapping (or its JSON text) with
    ``sections: [{"section"|"name", "samples"|"code_samples": [{"code", "language"}]}]``
    and/or top-level ``demo_samples`` / ``exercise_samples``, or any object with
    those attributes (e.g. :class:`~ddi_ai.templates.lesson_scripts.LessonScriptContext`).
    """
    if script is None:
        return []
    if isinstance(script, (str, bytes)):
        try:
            script = json.loads(script)
        except ValueError:
            return []
    out: list[dict[str, str]] = []

    def get(key: str) -> Any:
        return script.get(key) if isinstance(script, Mapping) else getattr(script, key, None)

    for key, section in (("demo_samples", "demo"), ("exercise_samples", "exercise")):
        for value in get(key) or []:
            if (s := _sample(section, value)) is not None:
                out.append(s)
    for sec in get("sections") or []:
        if not isinstance(sec, Mapping):
            continue
        name = str(sec.get("section") or sec.get("name") or "section")
        for value in list(sec.get("samples") or []) + list(sec.get("code_samples") or []):
            if (s := _sample(name, value)) is not None:
                out.append(s)
    return out[:MAX_SAMPLES]


def script_commands(script: Any) -> list[str]:
    """Every terminal command listed in the script's section samples (``samples[].commands``)."""
    if isinstance(script, (str, bytes)):
        try:
            script = json.loads(script)
        except ValueError:
            return []
    if script is not None and not isinstance(script, Mapping) and hasattr(script, "to_dict"):
        script = script.to_dict()
    if not isinstance(script, Mapping):
        return []
    out: list[str] = []
    for sec in script.get("sections") or []:
        if not isinstance(sec, Mapping):
            continue
        for sample in sec.get("samples") or []:
            if isinstance(sample, Mapping):
                out += [str(c) for c in sample.get("commands") or [] if str(c).strip()]
    return out


def infer_environment(lesson: Lesson, samples: Sequence[Mapping[str, str]] = (), subject: str = "") -> str:
    """Starter environment for a lesson (the LLM may still choose another allowed one)."""
    modality = lesson.practice.modality if lesson.practice else "terminal_sandbox"
    if modality in _MODALITY_ENV:
        return _MODALITY_ENV[modality]
    p = lesson.practice
    text = " ".join(
        x for x in (subject, lesson.title, lesson.summary, p.task if p else None, p.validator_hint if p else None) if x
    )
    for env, pattern in _ENV_KEYWORDS:
        if pattern.search(text):
            return env
    for s in samples:
        env = _LANGUAGE_ENV.get(s.get("language", ""))
        if env:
            return env
    return _MODALITY_DEFAULT_ENV.get(modality, "linux-shell")


def _minify(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _slug_id(value: str, fallback: str) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", value.strip().lower()).strip("-._")[:64]
    return slug or fallback


# ------------------------------------------------------------------ agent


class SandboxBuilder(SubAgent):
    name = "sandbox_builder"
    role = "sandbox_builder"

    def __init__(
        self,
        llm: LLMClient,
        *,
        storage: FileStorage | None = None,
        sandbox_config: SandboxSection | None = None,
        prompt_version: str = "v1",
    ) -> None:
        super().__init__(llm, prompt_version=prompt_version)
        self.storage = storage
        if sandbox_config is None:
            sandbox_config = getattr(getattr(llm, "_config", None), "sandbox", None)
        self.config = sandbox_config if isinstance(sandbox_config, SandboxSection) else SandboxSection()

    # ------------------------------------------------------------ public

    async def build(
        self,
        lesson: Lesson,
        script: Any = None,
        *,
        course_title: str = "",
        subject: str = "",
        slug: str | None = None,
        force: bool = False,
    ) -> SandboxBuildResult | None:
        """Sandbox spec for ``lesson``, or ``None`` when its practice is not sandbox-style.

        With ``storage`` and ``slug``, a saved spec made from the same inputs
        (:meth:`fingerprint`) is returned without an LLM call unless ``force``.
        Only LLM-made specs are recorded as reusable (a fallback is retried).

        Raises:
            BudgetExceededError / LLMConfigError / LLMAccountError: from the LLM client (no
                silent fallback when the run is out of budget, misconfigured, or the provider
                account has no credit / a bad key).
        """
        if not needs_sandbox(lesson):
            return None
        samples = script_samples(script)
        env = infer_environment(lesson, samples, subject)
        fp = self.fingerprint(lesson, script, env, course_title=course_title, subject=subject)
        if not force and (reused := self._reusable(slug, lesson.id, fp)) is not None:
            return reused
        usage = self.llm.usage
        cost_before, tokens_before = Decimal(str(usage.cost_usd)), int(usage.total_tokens)
        warnings: list[str] = []

        try:
            draft, _ = await self.llm.complete_json(
                self.build_messages(lesson, samples, env, course_title=course_title, subject=subject),
                SandboxDraft,
                role=self.role,
            )
            spec = self.spec_from_draft(draft, lesson, warnings)
        except (BudgetExceededError, LLMConfigError, LLMAccountError):
            raise
        except LLMError as exc:
            warnings.append(f"sandbox draft unavailable, using the {env} template: {exc}")
            spec = self.fallback_spec(lesson, env)
        except DraftRejected as exc:
            warnings.append(f"sandbox draft rejected, using the {env} template: {exc}")
            spec = self.fallback_spec(lesson, env)

        if spec.requires_dind and not self.config.allow_dind:
            warnings.append(
                "this sandbox needs Docker-in-Docker; it can only start when sandbox.allow_dind is true"
            )
        key = None
        if self.storage is not None and slug:
            key = self.storage.save(sandbox_spec_key(slug, lesson.id), spec.to_json().encode("utf-8"))
            if spec.source == "llm":
                remember(self.storage, slug, REUSE_STAGE, lesson.id, fp, [key])
            else:
                forget(self.storage, slug, REUSE_STAGE, lesson.id)
        return SandboxBuildResult(
            spec=spec,
            warnings=warnings,
            storage_key=key,
            cost_usd=Decimal(str(usage.cost_usd)) - cost_before,
            tokens=int(usage.total_tokens) - tokens_before,
        )

    # ------------------------------------------------------------- reuse

    def fingerprint(
        self, lesson: Lesson, script: Any, env: str, *, course_title: str = "", subject: str = ""
    ) -> str:
        """Everything the draft depends on: lesson plan, script samples / commands, env, config, prompt."""
        cfg = self.config
        return fingerprint(
            "sandbox",
            {
                "lesson": {
                    "id": lesson.id,
                    "title": lesson.title,
                    "summary": lesson.summary,
                    "practice": lesson.practice.model_dump(mode="json") if lesson.practice else None,
                },
                "samples": script_samples(script),
                "commands": script_commands(script),
                "environment": env,
                "course_title": course_title,
                "subject": subject,
                "config": {
                    "allow_dind": cfg.allow_dind,
                    "network_enabled": cfg.network_enabled,
                    "cpu_limit": cfg.cpu_limit,
                    "memory_mb": cfg.memory_mb,
                    "disk_mb": cfg.disk_mb,
                    "pids_limit": cfg.pids_limit,
                    "ttl_seconds": cfg.ttl_seconds,
                },
                "prompt_version": self.prompt_version,
                "model": route_model(self.llm, self.role),
            },
        )

    def _reusable(self, slug: str | None, lesson_id: str, fp: str) -> SandboxBuildResult | None:
        if self.storage is None or not slug:
            return None
        if reusable_outputs(self.storage, slug, REUSE_STAGE, lesson_id, fp) is None:
            return None
        key = sandbox_spec_key(slug, lesson_id)
        try:
            spec = SandboxSpec.from_json(self.storage.read_bytes(key))
        except (OSError, ValueError):  # ValidationError is a ValueError
            return None
        logger.info("%s/%s: sandbox spec unchanged; reused", slug, lesson_id)
        warnings = []
        if spec.requires_dind and not self.config.allow_dind:
            warnings.append(
                "this sandbox needs Docker-in-Docker; it can only start when sandbox.allow_dind is true"
            )
        return SandboxBuildResult(spec=spec, warnings=warnings, storage_key=key, reused=True)

    # ---------------------------------------------------------- messages

    def build_messages(
        self,
        lesson: Lesson,
        samples: Sequence[Mapping[str, str]],
        env: str,
        *,
        course_title: str = "",
        subject: str = "",
    ) -> list[dict[str, Any]]:
        p = lesson.practice
        messages = self.new_conversation()
        messages.append(
            {
                "role": "user",
                "content": self.prompt(
                    "build",
                    course_title=course_title or "not given",
                    subject=subject or "not given",
                    lesson_id=lesson.id,
                    lesson_title=lesson.title,
                    summary=lesson.summary or "none",
                    modality=p.modality if p else "terminal_sandbox",
                    task=(p.task if p and p.task else "derive it from the lesson"),
                    validator_hint=(p.validator_hint if p and p.validator_hint else "derive it from the task"),
                    environment=env,
                    images=_minify({k: list(v) for k, v in IMAGE_ALLOW_LIST.items()}),
                    bash_images=", ".join(sorted(IMAGES_WITH_BASH)),
                    egress="yes" if self.config.network_enabled else "no",
                    dind="yes" if self.config.allow_dind else "no (Docker lessons still get a spec)",
                    samples=_minify(list(samples)) if samples else "none",
                    example_validator=load_validator(env).content.strip(),
                ),
            }
        )
        return messages

    # -------------------------------------------------------- conversion

    def spec_from_draft(self, draft: SandboxDraft, lesson: Lesson, warnings: list[str]) -> SandboxSpec:
        """Validated spec from the model's draft. Raises :class:`DraftRejected`."""
        problems: list[str] = []
        env = draft.environment.strip().lower()
        if env not in ENVIRONMENTS:
            raise DraftRejected(f"unknown environment {draft.environment!r}")
        image = draft.image.strip()
        if image not in IMAGE_ALLOW_LIST[env]:
            raise DraftRejected(
                f"image {image!r} is not on the allow-list for {env!r} ({', '.join(IMAGE_ALLOW_LIST[env])})"
            )

        egress = bool(draft.allow_egress)
        if egress and not self.config.network_enabled:
            warnings.append("draft asked for outbound network; disabled (sandbox.network_enabled is false)")
            egress = False
        has_bash = image in IMAGES_WITH_BASH

        validators: list[ValidatorScript] = []
        for i, v in enumerate(draft.validators, start=1):
            vid = _slug_id(v.id, f"check-{i}")
            content = v.content.replace("\r\n", "\n")
            issues = lint_script(content, allow_egress=egress, has_bash=has_bash)
            if issues:
                problems.append(f"validator {vid}: {'; '.join(issues)}")
                continue
            try:
                validators.append(
                    ValidatorScript(
                        id=vid,
                        filename=(v.filename or f"{vid}.sh").strip(),
                        content=content,
                        timeout_seconds=max(1, min(v.timeout_seconds, 120)),
                    )
                )
            except ValidationError as exc:
                problems.append(f"validator {vid}: {exc.errors()[0]['msg']}")

        solution = draft.reference_solution.replace("\r\n", "\n") if draft.reference_solution else None
        if solution:
            issues = lint_script(solution, allow_egress=egress, require_json=False, has_bash=has_bash)
            if issues:
                problems.append(f"reference solution: {'; '.join(issues)}")
        else:
            warnings.append("draft has no reference solution; the publish gate (Req 16.16) needs one")

        if problems:
            raise DraftRejected("; ".join(problems))

        requires_dind = env == "docker" or bool(draft.requires_dind)
        mentions_registry = any("registry:5000" in v.content for v in validators) or "registry:5000" in (solution or "")
        registry = requires_dind and (bool(draft.registry) or mentions_registry)

        res = draft.resources
        resources = SandboxResources(
            cpus=min(res.cpus or 1.0, self.config.cpu_limit, 4.0),
            memory_mb=max(64, min(res.memory_mb or 1024, self.config.memory_mb, 8192)),
            disk_mb=max(16, min(res.disk_mb or 1024, self.config.disk_mb, 8192)),
            pids_limit=min(256, self.config.pids_limit),
        )
        ttl_cap = max(MIN_TTL_MINUTES, min(MAX_TTL_MINUTES, self.config.ttl_seconds // 60))
        ttl = max(MIN_TTL_MINUTES, min(draft.ttl_minutes or 60, ttl_cap))

        try:
            return SandboxSpec(
                lesson_id=lesson.id,
                title=(draft.title.strip() or lesson.title)[:200],
                environment=env,  # type: ignore[arg-type]
                image=image,
                starter_files=[
                    StarterFile(path=f.path, content=f.content, executable=f.executable)
                    for f in draft.starter_files
                ],
                tasks=[
                    SandboxTask(
                        id=_slug_id(t.id, f"task-{i}"),
                        title=(t.title.strip() or f"Task {i}")[:200],
                        instruction=t.instruction.strip(),
                        hints=[h.strip() for h in t.hints if h.strip()][:5],
                        validator_id=_slug_id(t.validator_id, ""),
                    )
                    for i, t in enumerate(draft.tasks, start=1)
                ],
                validators=validators,
                reference_solution=solution,
                resources=resources,
                ttl_minutes=ttl,
                allow_egress=egress,
                requires_dind=requires_dind,
                registry=registry,
                read_only_rootfs=True,
                source="llm",
            )
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first["loc"]) or "spec"
            raise DraftRejected(f"invalid sandbox spec ({where}): {first['msg']}") from exc

    # ---------------------------------------------------------- fallback

    def fallback_spec(self, lesson: Lesson, env: str) -> SandboxSpec:
        """Deterministic spec from the environment's starter template and example validator."""
        title, instruction, hints = _FALLBACK_TASKS[env]
        validator = load_validator(env)
        files = load_starter_files(env)
        p = lesson.practice
        context = [f"# {lesson.title}", ""]
        if p and p.task:
            context += [f"Lesson task: {p.task}", ""]
        context += ["The exercise in README.md practises this lesson in a ready-made sandbox."]
        files.append(StarterFile(path="LESSON.md", content="\n".join(context) + "\n"))
        docker = env == "docker"
        return SandboxSpec(
            lesson_id=lesson.id,
            title=lesson.title,
            environment=env,  # type: ignore[arg-type]
            image=DEFAULT_IMAGE[env],
            starter_files=files,
            tasks=[
                SandboxTask(
                    id="task-1", title=title, instruction=instruction, hints=list(hints), validator_id=validator.id
                )
            ],
            validators=[validator],
            reference_solution=load_reference_solution(env),
            resources=SandboxResources(
                cpus=min(1.0, self.config.cpu_limit),
                memory_mb=min(1024, self.config.memory_mb),
                disk_mb=min(1024, self.config.disk_mb),
                pids_limit=min(256, self.config.pids_limit),
            ),
            ttl_minutes=max(MIN_TTL_MINUTES, min(60, self.config.ttl_seconds // 60, MAX_TTL_MINUTES)),
            requires_dind=docker,
            registry=docker,
            source="fallback",
            notes=[FALLBACK_NOTE],
        )


__all__ = [
    "BUILDABLE_MODALITIES",
    "INSTALL_BASE_IMAGE",
    "NOT_RECORDED_LABEL",
    "DraftRejected",
    "InstallSandboxSpec",
    "SandboxBuildResult",
    "SandboxBuilder",
    "SandboxDraft",
    "infer_environment",
    "install_blocked_reason",
    "install_sandbox_spec",
    "install_spec_key",
    "needs_sandbox",
    "sandbox_spec_key",
    "script_commands",
    "script_samples",
    "uses_install_sandbox",
]
