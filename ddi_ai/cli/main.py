"""``ddi``: one command from a program name to a course (tasks 27.1 / 27.2, Req 1.1 / 2.7).

Usage::

    ddi make "Docker" [--mode auto|review|plan] [--voice-profile ID|NAME] [--hours H]
        [--level beginner|intermediate|advanced] [--language en] [--cost-cap USD]
        [--profile dev|test|prod] [--yes]
    ddi generate --program "Docker" ...          # alias of ``make``
    ddi resume RUN_ID [--from PHASE] [--voice-profile ID|NAME|stock] [--cost-cap USD]
        [--force-scripts] [--yes]
    ddi voice-apply --voice "My Voice"|NAME@VERSION [--voice-version N] --course docker --course devops
        [--lessons ...] [--cost-cap USD] [--force-scripts] [--yes]
    ddi voice link --profile NAME[@VERSION] --elevenlabs-voice-id ID --i-attest-own-voice
        [--config-profile dev|test|prod]   # link a voice you cloned on ElevenLabs yourself
    ddi status RUN_ID
    ddi list courses|voices|runs
    ddi admin bootstrap --email ADDRESS [--profile ...]   # first Admin; hidden password prompt
    ddi security migrate-pii [--dry-run] [--batch-size N]  # after 0005-0010, before 0011
    ddi visuals rerender --course docker --course devops [--force-scripts]  # typed confirmation, no --yes

``--voice-profile`` / ``--voice`` take a profile id, ``stock``, or a profile
*name* (case-insensitive): a name is looked up in the database (the same query
as ``ddi list voices --all``) and must match exactly one active profile.

The phase loop is not reimplemented here: ``make``/``generate``/``resume``
build an argv for :func:`ddi_ai.orchestrator.agent.main` and pass it a Rich
progress callback plus an interactive approval callback.

Modes (Req 2.7): ``auto`` runs straight through; ``review`` pauses after SPEC
(and after VERIFY once that phase is enabled), prints a summary and asks to
approve; ``plan`` maps to the orchestrator's ``plan-only`` and stops after
SPEC. Rejecting (or a non-interactive prompt without ``--yes``) leaves the run
paused and resumable with ``ddi resume RUN_ID``.

Exit codes: 0 ok, 1 failure, 2 usage error, 3 aborted by the user (paused).

Never prints configuration values or exception messages from the database
layer (they can contain connection URLs); only exception type names.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from enum import Enum
from typing import Annotated, Any, NoReturn, Optional
from uuid import UUID

import typer
from rich.console import Console
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.markup import escape
from rich.table import Table

from ddi_ai.models.run import GenerationRun, RunPhase
from ddi_ai.orchestrator.agent import PHASE_ORDER, is_stock_voice, slugify
from ddi_ai.utils.proactor import use_selector_event_loop_on_windows

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2
EXIT_ABORTED = 3


def _cli_app_name() -> str:
    """``app.name`` for the CLI help (Req 1.4).

    The help text is built at import time, so this reads the configuration once. When the
    configuration cannot be loaded the default app name is used and the help still renders.
    """
    from ddi_ai.config.schema import DEFAULT_APP_NAME

    try:
        from ddi_ai.config.loader import load_config

        return load_config().app.name
    except Exception:  # noqa: BLE001 - help text must render without a valid configuration
        return DEFAULT_APP_NAME


app = typer.Typer(
    name="luim",
    help=f"{_cli_app_name()}: turn a program name into a full course.",
    no_args_is_help=True,
    add_completion=False,
)


@app.callback()
def _setup() -> None:
    # Runs before every subcommand (``ddi`` script and ``python -m ddi_ai.cli.main``); no
    # docstring so the app help stays the one passed to ``typer.Typer``.
    # psycopg async (voice profiles, list voices) rejects Windows' default ProactorEventLoop.
    use_selector_event_loop_on_windows()


# Tables go to stdout; progress, prompts and status messages to stderr.
out = Console()
err = Console(stderr=True)


class Mode(str, Enum):
    auto = "auto"
    review = "review"
    plan = "plan"


# CLI mode -> orchestrator RunMode.
MODE_MAP: dict[Mode, str] = {Mode.auto: "auto", Mode.review: "review", Mode.plan: "plan-only"}


class Level(str, Enum):
    beginner = "beginner"
    intermediate = "intermediate"
    advanced = "advanced"


class Profile(str, Enum):
    dev = "dev"
    test = "test"
    prod = "prod"


class Store(str, Enum):
    redis = "redis"
    memory = "memory"


class Research(str, Enum):
    live = "live"
    placeholder = "placeholder"


class ListKind(str, Enum):
    courses = "courses"
    voices = "voices"
    runs = "runs"


Phase = Enum("Phase", [(p, p) for p in PHASE_ORDER], type=str)  # type: ignore[misc]


# --------------------------------------------------------------- seams


def _orchestrator_main(argv: list[str], **kwargs: Any) -> int:
    """The orchestrator entry point (monkeypatched in tests)."""
    from ddi_ai.orchestrator.agent import main

    return main(argv, **kwargs)


def _get_storage() -> Any:
    from ddi_ai.storage.files import get_storage

    return get_storage()


def _open_store(state: Store | None, profile: Profile | None) -> Any:
    from ddi_ai.config.loader import load_config
    from ddi_ai.orchestrator.agent import _open_state_manager

    config = load_config(profile.value if profile else None)
    return _open_state_manager((state or Store.redis).value, config)


async def _fetch_voices(include_all: bool = False) -> list[Any]:
    from ddi_ai.db.session import get_async_engine, get_async_sessionmaker
    from ddi_ai.storage.voice_repository import VoiceRepository

    try:
        async with get_async_sessionmaker()() as session:
            repo = VoiceRepository(session)
            return list(await (repo.list_all() if include_all else repo.list_active()))
    finally:
        await get_async_engine().dispose()


# ------------------------------------------------------- run execution


def exit_code_for(rc: int) -> int:
    """Map :func:`ddi_ai.orchestrator.agent.main` codes to the CLI contract."""
    return {0: EXIT_OK, 2: EXIT_USAGE, 3: EXIT_ABORTED, 130: EXIT_ABORTED}.get(rc, EXIT_FAILURE)


def _spec_summary(state: Mapping[str, Any]) -> Table | None:
    spec = state.get("spec") or {}
    seasons = (spec.get("outline") or {}).get("seasons") or []
    table = Table(title="Planned course", show_lines=False)
    table.add_column("Season", justify="right")
    table.add_column("Title")
    table.add_column("Lessons", justify="right")
    for season in seasons:
        if isinstance(season, Mapping):
            table.add_row(
                str(season.get("number", "?")),
                escape(str(season.get("title", ""))),
                str(len(season.get("lessons") or [])),
            )
    return table if seasons else None


def render_review_summary(console: Console, run: GenerationRun, state: Mapping[str, Any]) -> None:
    """What the reviewer sees at a gate: seasons/lessons and spec document paths."""
    spec = state.get("spec") or {}
    console.print(f"[bold]Review gate after {run.phase.upper()}[/bold] ({escape(run.program_name)})")
    console.print(f"run id: {run.id}", soft_wrap=True)
    table = _spec_summary(state)
    if table is not None:
        console.print(table)
    else:
        console.print("no seasons planned (placeholder spec)")
    if spec.get("lesson_count") is not None:
        console.print(f"lessons: {spec['lesson_count']}; total minutes: {spec.get('total_minutes', '?')}")
    documents = spec.get("documents") or []
    if documents:
        console.print("spec documents:")
        for key in documents:
            console.print(f"  {escape(str(key))}", soft_wrap=True)
    verify = state.get("verify")
    if run.phase == "verify" and isinstance(verify, Mapping) and verify.get("summary"):
        console.print(f"verify: {escape(str(verify['summary']))}")
    console.print(f"cost so far: ${run.cost_usd:.4f}")


class RunTracker:
    """Rich progress bar fed by the orchestrator's progress callback, plus the approval prompt."""

    def __init__(self, console: Console, *, yes: bool) -> None:
        self.console = console
        self.yes = yes
        self.run_id: str | None = None
        self.run: GenerationRun | None = None  # last run seen by a callback (status/error after the run)
        self.progress = Progress(
            SpinnerColumn(),
            TextColumn("{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            console=console,
        )
        self.task_id: Any = None

    def __enter__(self) -> RunTracker:
        self.progress.start()
        self.task_id = self.progress.add_task("starting", total=len(PHASE_ORDER))
        return self

    def __exit__(self, *exc: object) -> None:
        self.progress.stop()

    def on_progress(self, run: GenerationRun, phase: RunPhase, event: str) -> None:
        self.run_id = str(run.id)
        self.run = run
        index = PHASE_ORDER.index(phase)
        if event == "started":
            self.progress.update(self.task_id, description=f"{phase} ...", completed=index)
        else:
            self.progress.update(self.task_id, description=f"{phase} {event}", completed=index + 1)

    def approve(self, run: GenerationRun, state: Mapping[str, Any]) -> bool:
        self.run_id = str(run.id)
        self.progress.stop()
        try:
            render_review_summary(self.console, run, state)
            if self.yes:
                self.console.print("approved (--yes)")
                return True
            try:
                return typer.confirm(f"Approve {run.phase} and continue?", default=False)
            except typer.Abort:  # EOF / Ctrl+C at the prompt: do not approve
                return False
        finally:
            self.progress.start()


def _run_orchestrator(argv: list[str], *, yes: bool) -> tuple[int, RunTracker]:
    """Run the orchestrator with progress/approval callbacks; returns (CLI exit code, tracker)."""
    tracker = RunTracker(err, yes=yes)
    with tracker:
        try:
            rc = _orchestrator_main(argv, approval=tracker.approve, progress=tracker.on_progress)
        except KeyboardInterrupt:
            rc = 130
    code = exit_code_for(rc)
    _report_outcome(code, tracker)
    return code, tracker


def _execute(argv: list[str], *, yes: bool) -> NoReturn:
    code, _ = _run_orchestrator(argv, yes=yes)
    raise typer.Exit(code)


def _report_outcome(code: int, tracker: RunTracker) -> None:
    if code == EXIT_ABORTED:
        hint = f"ddi resume {tracker.run_id}" if tracker.run_id else "ddi resume RUN_ID"
        err.print("aborted by user; the run is paused and resumable with:")
        err.print(f"  {hint}", soft_wrap=True)
    elif code == EXIT_OK:
        err.print("done")
    elif code == EXIT_FAILURE and tracker.run is not None:
        print_account_error(err, tracker.run)


ACCOUNT_ERROR_PREFIX = "LLMAccountError: "


def account_error_message(run: GenerationRun) -> str | None:
    """The LLM account problem (no credit, bad key, no permission) a failed run stopped on, else None."""
    error = run.error or ""
    if run.status != "failed" or not error.startswith(ACCOUNT_ERROR_PREFIX):
        return None
    return error[len(ACCOUNT_ERROR_PREFIX):]


def print_account_error(console: Console, run: GenerationRun) -> bool:
    """Print an LLM account failure prominently (red) with the resume command. True if printed."""
    message = account_error_message(run)
    if message is None:
        return False
    console.print("")
    console.print("[bold red]LLM provider account problem: the run stopped.[/bold red]")
    console.print(f"[red]{escape(message)}[/red]", soft_wrap=True)
    console.print("[bold]After fixing it, continue the run with:[/bold]")
    console.print(f"  ddi resume {run.id}", soft_wrap=True, markup=False)
    return True


# ----------------------------------------------------- voice selection


class VoiceSelectionError(ValueError):
    """A voice profile name did not resolve to exactly one active profile."""


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _profile_status(profile: Any) -> str:
    return str(getattr(profile, "status", "?"))


_NAME_AT_VERSION = re.compile(r"^(?P<name>.+?)\s*@\s*v?(?P<version>\d+)$", re.IGNORECASE)


def split_voice_version(value: str, version: int | None = None) -> tuple[str, int | None]:
    """``"kondeysvoice@1"`` -> ``("kondeysvoice", 1)``; a plain name keeps ``version``.

    Raises :class:`VoiceSelectionError` when ``name@N`` and ``version`` disagree.
    """
    text = value.strip()
    m = _NAME_AT_VERSION.match(text)
    if m is None:
        return text, version
    name, at = m.group("name").strip(), int(m.group("version"))
    if version is not None and version != at:
        raise VoiceSelectionError(f"'{text}' asks for version {at} but --voice-version is {version}")
    return name, at


def match_voice_profile(profiles: Sequence[Any], name: str, version: int | None = None) -> Any:
    """The single *active* profile named ``name`` (case-insensitive, trimmed), optionally of ``version``.

    ``name`` may carry the version as ``name@N`` (e.g. ``kondeysvoice@1``). With a
    version, exactly that version is used: when it is not active the error names its
    status, and another version is never picked instead (bugfix 2.20).

    Raises :class:`VoiceSelectionError` when nothing matches (listing the
    available names and statuses), when several active profiles share the name
    (asking for the id or a version), or when the matches are not active.
    """
    exact = name.strip().casefold()
    if version is None and any(str(p.name).strip().casefold() == exact for p in profiles):
        shown = name.strip()  # a profile literally named "x@1" wins over the version syntax
    else:
        shown, version = split_voice_version(name, version)
    wanted = shown.casefold()
    matches = [p for p in profiles if str(p.name).strip().casefold() == wanted]
    if matches and version is not None:
        return _match_voice_version(matches, shown, version)
    if not matches:
        if not profiles:
            raise VoiceSelectionError(
                f"no voice profile named '{shown}'; there are no voice profiles (enroll one in the dashboard)"
            )
        available = ", ".join(dict.fromkeys(f"'{p.name}' ({_profile_status(p)})" for p in profiles))
        raise VoiceSelectionError(f"no voice profile named '{shown}'; available: {available}")
    active = [p for p in matches if _profile_status(p) == "active"]
    if len(active) == 1:
        return active[0]
    if active:
        ids = ", ".join(f"{p.id} (version {p.version})" for p in active)
        raise VoiceSelectionError(
            f"several active voice profiles are named '{shown}': {ids}; pass the profile id instead "
            f"(or '{shown}@VERSION' / --voice-version)"
        )
    statuses = " / ".join(dict.fromkeys(_profile_status(p) for p in matches))
    raise VoiceSelectionError(f"voice profile '{matches[0].name}' is {statuses}; activate it in the dashboard")


def _match_voice_version(matches: Sequence[Any], shown: str, version: int) -> Any:
    """The single profile of ``version`` among same-name ``matches``; it must be active."""
    chosen = [p for p in matches if getattr(p, "version", None) == version]
    if not chosen:
        available = ", ".join(f"{getattr(p, 'version', '?')} ({_profile_status(p)})" for p in matches)
        raise VoiceSelectionError(
            f"voice profile '{matches[0].name}' has no version {version}; available versions: {available}"
        )
    active = [p for p in chosen if _profile_status(p) == "active"]
    if len(active) == 1:
        return active[0]
    if active:
        ids = ", ".join(str(p.id) for p in active)
        raise VoiceSelectionError(
            f"several active voice profiles are named '{shown}' version {version}: {ids}; pass the profile id instead"
        )
    statuses = " / ".join(dict.fromkeys(_profile_status(p) for p in chosen))
    raise VoiceSelectionError(
        f"voice profile '{chosen[0].name}' version {version} is {statuses}, not active; "
        "activate it in the dashboard (another version is never used instead)"
    )


def resolve_voice_profile(value: str | None, version: int | None = None) -> str | None:
    """``--voice-profile`` value -> what the orchestrator gets.

    None, ``stock`` and UUIDs pass through unchanged; anything else is a
    profile name (``name`` or ``name@N``; ``version`` = ``--voice-version``)
    looked up with :func:`_fetch_voices` (all statuses). Runs
    inside a Typer command, so the ``_setup`` callback has already installed
    the selector event loop policy psycopg needs on Windows.
    """
    if value is None or is_stock_voice(value) or _is_uuid(value.strip()):
        return value
    try:
        profiles = asyncio.run(_fetch_voices(include_all=True))
    except Exception as exc:  # noqa: BLE001 - messages may embed the DB URL; print the type only
        err.print(
            f"database unreachable ({type(exc).__name__}); cannot look up voice profile names. "
            "Start Postgres or pass the profile id",
            markup=False, soft_wrap=True,
        )
        raise typer.Exit(EXIT_FAILURE) from None
    try:
        chosen = match_voice_profile(profiles, value, version=version)
    except VoiceSelectionError as exc:
        err.print(f"error: {exc}", markup=False, soft_wrap=True, highlight=False)
        raise typer.Exit(EXIT_USAGE) from None
    shown_version = f" v{chosen.version}" if version is not None or "@" in value else ""
    err.print(f"using voice profile '{chosen.name}'{shown_version} ({chosen.id})", markup=False, soft_wrap=True,
              highlight=False)  # fmt: skip
    return str(chosen.id)


def build_generate_argv(
    program: str,
    *,
    mode: Mode,
    voice_profile: str | None,
    hours: float | None,
    level: Level,
    language: str,
    cost_cap: float | None,
    profile: Profile | None,
    state: Store | None,
    research: Research | None,
    json_output: bool,
    lessons: str | None = None,
) -> list[str]:
    argv = ["--program", program, "--mode", MODE_MAP[mode], "--level", level.value, "--language", language]
    if lessons:
        argv += ["--lessons", lessons]
    if voice_profile:
        argv += ["--voice-profile", voice_profile]
    if hours is not None:
        argv += ["--hours", str(hours)]
    if cost_cap is not None:
        argv += ["--cost-cap", str(cost_cap)]
    if profile is not None:
        argv += ["--profile", profile.value]
    if state is not None:
        argv += ["--state", state.value]
    if research is not None:
        argv += ["--research", research.value]
    if json_output:
        argv.append("--json")
    return argv


# Shared option declarations for ``make`` and ``generate``.
VoiceOpt = Annotated[Optional[str], typer.Option(
    "--voice-profile",
    help="voice profile id or name for narration ('stock' = stock voice; default: voice.default_profile_id)")]
ModeOpt = Annotated[Mode, typer.Option("--mode", help="auto: no approval; review: approve after SPEC/VERIFY; plan: stop after SPEC")]
HoursOpt = Annotated[Optional[float], typer.Option("--hours", help="target total course length in hours")]
LevelOpt = Annotated[Level, typer.Option("--level")]
LanguageOpt = Annotated[str, typer.Option("--language")]
CostCapOpt = Annotated[Optional[float], typer.Option("--cost-cap", help="per-run cost ceiling in USD")]
ProfileOpt = Annotated[Optional[Profile], typer.Option("--profile", help="config profile")]
YesOpt = Annotated[bool, typer.Option("--yes", "-y", help="approve review gates without prompting")]
ForceScriptsOpt = Annotated[bool, typer.Option(
    "--force-scripts", help="rewrite technical scripts not written under the current demo policy")]
StoreOpt = Annotated[Optional[Store], typer.Option("--state", help="checkpoint store (default: redis)")]
ResearchOpt = Annotated[Optional[Research], typer.Option("--research", help="UNDERSTAND phase research (default: live)")]
JsonOpt = Annotated[bool, typer.Option("--json", help="print the final run and state as JSON")]
LessonsOpt = Annotated[Optional[str], typer.Option(
    "--lessons", help="partial run: only these lessons, e.g. s01e01,s01e02 (never published); resume: 'all' clears it")]


@app.command()
def make(
    program: Annotated[str, typer.Argument(help='program name, e.g. "Docker"')],
    voice_profile: VoiceOpt = None,
    mode: ModeOpt = Mode.auto,
    hours: HoursOpt = None,
    level: LevelOpt = Level.beginner,
    language: LanguageOpt = "en",
    cost_cap: CostCapOpt = None,
    profile: ProfileOpt = None,
    yes: YesOpt = False,
    state: StoreOpt = None,
    research: ResearchOpt = None,
    json_output: JsonOpt = False,
    lessons: LessonsOpt = None,
) -> None:
    """Generate a full course for PROGRAM."""
    argv = build_generate_argv(
        program, mode=mode, voice_profile=resolve_voice_profile(voice_profile), hours=hours, level=level,
        language=language, cost_cap=cost_cap, profile=profile, state=state,
        research=research, json_output=json_output, lessons=lessons,
    )
    _execute(argv, yes=yes)


@app.command()
def generate(
    program: Annotated[str, typer.Option("--program", help='program name, e.g. "Docker"')],
    voice_profile: VoiceOpt = None,
    mode: ModeOpt = Mode.auto,
    hours: HoursOpt = None,
    level: LevelOpt = Level.beginner,
    language: LanguageOpt = "en",
    cost_cap: CostCapOpt = None,
    profile: ProfileOpt = None,
    yes: YesOpt = False,
    state: StoreOpt = None,
    research: ResearchOpt = None,
    json_output: JsonOpt = False,
) -> None:
    """Alias of ``make`` (``--program`` instead of a positional argument)."""
    make(
        program, voice_profile=voice_profile, mode=mode, hours=hours, level=level,
        language=language, cost_cap=cost_cap, profile=profile, yes=yes, state=state,
        research=research, json_output=json_output,
    )


def _require_uuid(run_id: str) -> str:
    try:
        return str(UUID(run_id))
    except ValueError:
        err.print(f"error: invalid run id {run_id!r}")
        raise typer.Exit(EXIT_USAGE) from None


@app.command()
def resume(
    run_id: Annotated[str, typer.Argument(help="run id printed by `ddi make`")],
    from_phase: Annotated[Optional[Phase], typer.Option("--from", help="restart from this phase")] = None,  # type: ignore[valid-type]
    yes: YesOpt = False,
    profile: ProfileOpt = None,
    state: StoreOpt = None,
    research: ResearchOpt = None,
    lessons: LessonsOpt = None,
    voice_profile: VoiceOpt = None,
    cost_cap: CostCapOpt = None,
    force_scripts: ForceScriptsOpt = False,
) -> None:
    """Continue a paused, failed or crashed run.

    ``--voice-profile ID|NAME`` switches the run's narration voice (``stock`` = stock voice);
    for a finished run add ``--from execute`` to re-narrate and re-render.
    ``--cost-cap USD`` replaces the run's stored cost cap (e.g. after it blocked a phase).
    ``--force-scripts`` rewrites technical scripts not yet written under the current demo policy.
    """
    key = _require_uuid(run_id)
    argv = build_resume_argv(
        key, from_phase=from_phase.value if from_phase is not None else None,
        voice_profile=resolve_voice_profile(voice_profile), lessons=lessons, cost_cap=cost_cap,
        profile=profile, state=state, research=research, force_scripts=force_scripts,
    )
    _execute(argv, yes=yes)


def build_resume_argv(
    run_id: str,
    *,
    from_phase: str | None = None,
    voice_profile: str | None = None,
    lessons: str | None = None,
    cost_cap: float | None = None,
    profile: Profile | None = None,
    state: Store | None = None,
    research: Research | None = None,
    force_scripts: bool = False,
) -> list[str]:
    """Orchestrator argv for ``ddi resume`` (also used by ``ddi voice-apply``)."""
    argv = ["--resume", run_id]
    if from_phase is not None:
        argv += ["--resume-from", from_phase]
    if cost_cap is not None:
        argv += ["--cost-cap", str(cost_cap)]
    if lessons:
        argv += ["--lessons", lessons]
    if voice_profile:
        argv += ["--voice-profile", voice_profile]
    if profile is not None:
        argv += ["--profile", profile.value]
    if state is not None:
        argv += ["--state", state.value]
    if research is not None:
        argv += ["--research", research.value]
    if force_scripts:
        argv.append("--force-scripts")
    return argv


# --------------------------------------------------------- voice-apply


def _spec_completed(run: GenerationRun, state: Mapping[str, Any]) -> bool:
    """SPEC is checkpointed as completed and planned a real course (not the placeholder)."""
    completed = run.checkpoint.completed_task_ids if run.checkpoint else []
    spec = state.get("spec")
    return "spec" in completed and isinstance(spec, Mapping) and spec.get("placeholder") is not True


def _run_slugs(run: GenerationRun, state: Mapping[str, Any]) -> set[str]:
    """Slugs a run answers to: its planned ``course_slug`` and the slugified program name."""
    slugs = {slugify(run.program_name)}
    for phase in ("spec", "execute"):
        section = state.get(phase)
        if isinstance(section, Mapping) and section.get("course_slug"):
            slugs.add(str(section["course_slug"]))
    return slugs


def select_course_run(
    loaded: Iterable[tuple[GenerationRun, Mapping[str, Any]]], course: str
) -> GenerationRun | None:
    """The most recently updated run for ``course`` (a slug or program name) whose SPEC completed."""
    slug = slugify(course)
    candidates = [run for run, state in loaded if _spec_completed(run, state) and slug in _run_slugs(run, state)]
    return max(candidates, key=lambda r: r.updated_at, default=None)


def course_run_summary(run: GenerationRun, state: Mapping[str, Any]) -> dict[str, Any]:
    """Narration lessons done/total, videos rendered, publish_allowed and cost of a run."""
    def section(parent: Mapping[str, Any], key: str) -> Mapping[str, Any]:
        value = parent.get(key)
        return value if isinstance(value, Mapping) else {}

    execute = section(state, "execute")
    narration = section(execute, "narration")
    done = len(section(narration, "lessons"))
    total = done + len(section(narration, "failed"))
    items = section(section(section(execute, "stages"), "videos"), "items")
    rendered = sum(1 for r in items.values() if isinstance(r, Mapping) and r.get("rendered"))
    verify = section(state, "verify")
    return {
        "run_id": str(run.id),
        "status": run.status,
        "narration_skipped": bool(narration.get("skipped")),
        "narration_done": done,
        "narration_total": total,
        "videos_rendered": rendered,
        "publish_allowed": verify.get("publish_allowed"),
        "cost_usd": run.cost_usd,
    }


def _load_all_runs(state: Store | None, profile: Profile | None) -> list[tuple[GenerationRun, Mapping[str, Any]]]:
    from ddi_ai.orchestrator.state_manager import STATE_STORE_HINT, StateStoreError

    store = _store_or_exit(state, profile)
    try:
        return [loaded for rid in store.list_run_ids() if (loaded := store.load(rid)) is not None]
    except StateStoreError as exc:
        err.print(f"run store unavailable: {exc}. {STATE_STORE_HINT}", markup=False)
        raise typer.Exit(EXIT_FAILURE) from None
    finally:
        _close(store)


def _load_run(run_id: str, state: Store | None, profile: Profile | None) -> tuple[GenerationRun, Mapping[str, Any]] | None:
    """Best effort: the run after it finished (None when the store cannot be read)."""
    try:
        store = _open_store(state, profile)
    except Exception:  # noqa: BLE001 - only the summary is lost
        return None
    try:
        return store.load(run_id)
    except Exception:  # noqa: BLE001
        return None
    finally:
        _close(store)


def _print_voice_apply_summary(rows: list[tuple[str, int, dict[str, Any] | None]]) -> None:
    table = Table(title="voice-apply")
    for column in ("course", "run", "status", "narration", "videos", "publish_allowed", "cost"):
        table.add_column(column)
    for course, code, summary in rows:
        if summary is None:
            table.add_row(escape(course), "-", f"exit {code}", "-", "-", "-", "-")
            continue
        narration = (
            "skipped" if summary["narration_skipped"]
            else f"{summary['narration_done']}/{summary['narration_total']}"
        )
        allowed = summary["publish_allowed"]
        table.add_row(
            escape(course), summary["run_id"], summary["status"], narration,
            str(summary["videos_rendered"]), "-" if allowed is None else str(bool(allowed)).lower(),
            f"${summary['cost_usd']:.4f}",
        )
    out.print(table)


@app.command("voice-apply")
def voice_apply(
    voice: Annotated[str, typer.Option(
        "--voice", help="voice profile name, name@VERSION or id ('stock' = stock voice)")],
    course: Annotated[list[str], typer.Option(
        "--course", help="course slug or program name; repeat for several courses")],
    voice_version: Annotated[Optional[int], typer.Option(
        "--voice-version", min=1, help="use exactly this version of the named voice profile")] = None,
    lessons: LessonsOpt = None,
    cost_cap: CostCapOpt = None,
    yes: YesOpt = False,
    profile: ProfileOpt = None,
    state: StoreOpt = None,
    research: ResearchOpt = None,
    force_scripts: ForceScriptsOpt = False,
) -> None:
    """Re-narrate and re-render existing courses in a voice.

    For each ``--course``, picks the most recent run whose SPEC completed and runs
    ``ddi resume RUN --from execute --voice-profile ID``, one course at a time.
    Every scripted lesson is narrated: lessons with no audio yet (a course rendered
    silent) get their first narration, the others are re-narrated in the new voice
    (the narration fingerprint includes the voice). Captions and transcripts are
    generated from the new audio, and ``narration/narrator.json`` records the voice.
    An unusable voice stops the run before any lesson video is rendered.
    Without ``--force-scripts``, talk-only hands-on lessons (scripts from an older demo
    policy) are listed with the rewrite estimate and need the typed confirmation phrase;
    declined, they stay unpublished ("talk-only hands-on lesson; script rewrite declined").
    """
    voice_id = resolve_voice_profile(voice, version=voice_version)
    courses = list(dict.fromkeys(slugify(c) for c in course))
    loaded = _load_all_runs(state, profile)
    selected: list[tuple[str, GenerationRun]] = []
    missing: list[str] = []
    for slug in courses:
        chosen = select_course_run(loaded, slug)
        if chosen is None:
            missing.append(slug)
        else:
            selected.append((slug, chosen))
    if missing:
        err.print(
            f"error: no run with a completed SPEC phase for: {', '.join(missing)} "
            "(see ddi list runs; start one with ddi make PROGRAM)",
            markup=False, soft_wrap=True,
        )
        raise typer.Exit(EXIT_FAILURE)

    # Talk-only hands-on lessons (scripts from an older demo policy) need a script rewrite before
    # their demos can be recorded: estimate + typed confirmation; declined = kept unpublished.
    rewrite = set() if force_scripts else _confirm_talk_only_rewrite([slug for slug, _ in selected], profile)
    rows: list[tuple[str, int, dict[str, Any] | None]] = []
    worst = EXIT_OK
    for slug, chosen in selected:
        err.print(f"{slug}: resuming run {chosen.id} from execute", markup=False, soft_wrap=True)
        argv = build_resume_argv(
            str(chosen.id), from_phase="execute", voice_profile=voice_id, lessons=lessons,
            cost_cap=cost_cap, profile=profile, state=state, research=research,
            force_scripts=force_scripts or slug in rewrite,
        )
        code, _ = _run_orchestrator(argv, yes=yes)
        after = _load_run(str(chosen.id), state, profile)
        rows.append((slug, code, course_run_summary(*after) if after is not None else None))
        if code != EXIT_OK and worst == EXIT_OK:
            worst = code
        if code == EXIT_ABORTED:
            err.print("stopping: remaining courses not processed", markup=False)
            break
    _print_voice_apply_summary(rows)
    raise typer.Exit(worst)


# --------------------------------------------------------------- voice

voice_app = typer.Typer(help="Voice profiles.", no_args_is_help=True)
app.add_typer(voice_app, name="voice")

# Same rule as the API (ddi_ai.api.routers.voice_verification.PROVIDER_VOICE_ID_PATTERN).
_ELEVENLABS_VOICE_ID = re.compile(r"^[A-Za-z0-9]{10,64}$")


def match_link_profile(profiles: Sequence[Any], ref: str) -> Any:
    """The single non-revoked profile ``ref`` names: an id, ``name`` or ``name@VERSION`` (case-insensitive).

    Unlike :func:`match_voice_profile` the profile need not be active yet (linking activates it).
    Raises :class:`VoiceSelectionError` when nothing or several profiles match.
    """
    text = ref.strip()
    if _is_uuid(text):
        wanted = UUID(text)
        by_id = [p for p in profiles if getattr(p, "id", None) == wanted]
        if not by_id:
            raise VoiceSelectionError(f"no voice profile with id {text}")
        if _profile_status(by_id[0]) == "revoked":
            raise VoiceSelectionError(f"voice profile {text} is revoked; enroll a new version")
        return by_id[0]
    name, version = split_voice_version(text)
    wanted_name = name.casefold()
    matches = [p for p in profiles if str(p.name).strip().casefold() == wanted_name]
    if version is not None:
        matches = [p for p in matches if getattr(p, "version", None) == version]
    usable = [p for p in matches if _profile_status(p) != "revoked"]
    shown = f"'{name}'" + (f" version {version}" if version is not None else "")
    if not usable:
        if matches:
            raise VoiceSelectionError(f"voice profile {shown} is revoked; enroll a new version")
        available = ", ".join(
            dict.fromkeys(f"'{p.name}' v{getattr(p, 'version', '?')} ({_profile_status(p)})" for p in profiles)
        )
        raise VoiceSelectionError(f"no voice profile {shown}; available: {available or 'none'}")
    if len(usable) > 1:
        ids = ", ".join(f"{p.id} (version {p.version}, {_profile_status(p)})" for p in usable)
        raise VoiceSelectionError(f"several voice profiles match {shown}: {ids}; pass NAME@VERSION or the profile id")
    return usable[0]


async def _link_voice_async(config: Any, ref: str, voice_id: str) -> tuple[Any, str]:
    """Resolve ``ref`` in the database and link ``voice_id`` as the profile's owner (no HTTP)."""
    from ddi_ai.api.auth import AuthUser
    from ddi_ai.api.deps import VoiceRepos, build_elevenlabs_provider
    from ddi_ai.api.deps import get_storage as storage_for
    from ddi_ai.api.routers.voice_verification import link_provider_voice
    from ddi_ai.branding.service import BrandingService
    from ddi_ai.branding.store import SqlBrandingStore
    from ddi_ai.db.session import get_async_engine, get_async_sessionmaker
    from ddi_ai.security.audit import AuditLog
    from ddi_ai.storage.voice_repository import VoiceRepository
    from ddi_ai.storage.voice_stores import FileConsentStore, SqlVoiceProfileStore

    try:
        async with get_async_sessionmaker()() as session:
            profiles = list(await VoiceRepository(session).list_all())
        chosen = match_link_profile(profiles, ref)
        # The operator acts as the profile's owner; link_provider_voice still requires the
        # consent's speaker to be that owner (a voice enrolled on someone's behalf is refused).
        owner = AuthUser(id=chosen.owner_id, email="cli@localhost", role="lecturer")
        repos = VoiceRepos(
            consents=FileConsentStore(storage_for(config)), profiles=SqlVoiceProfileStore(get_async_sessionmaker())
        )
        branding = BrandingService.from_config(config, SqlBrandingStore(get_async_sessionmaker(), audit_log=AuditLog()))
        return await link_provider_voice(
            config=config, repos=repos, user=owner, profile_id=chosen.id, provider_voice_id=voice_id,
            attest_own_voice=True, build_provider=build_elevenlabs_provider,
            product_name=(await branding.org_names()).product_name,
        )
    finally:
        await get_async_engine().dispose()


def _link_voice(config: Any, ref: str, voice_id: str) -> tuple[Any, str]:
    """Seam for tests: run :func:`_link_voice_async`."""
    return asyncio.run(_link_voice_async(config, ref, voice_id))


@voice_app.command("link")
def voice_link(
    voice_profile: Annotated[str, typer.Option(
        "--profile", help="voice profile: NAME, NAME@VERSION or id (e.g. kondeysvoice@1)")],
    elevenlabs_voice_id: Annotated[str, typer.Option(
        "--elevenlabs-voice-id", help="voice id from ElevenLabs > Voices > My Voices")],
    attest: Annotated[bool, typer.Option(
        "--i-attest-own-voice", help="I confirm: 'This is my own voice and I have the right to clone it.'")] = False,
    config_profile: Annotated[Optional[Profile], typer.Option(
        "--config-profile", help="config profile (default: DDI_PROFILE)")] = None,
) -> None:
    """Link a voice you cloned in your own ElevenLabs account to your voice profile.

    Same checks as ``POST /api/voice/profiles/{id}/link-provider-voice``: attestation
    mode, the consent's speaker is the profile owner, a signed in-force consent covering
    narration, and ElevenLabs must report the voice as cloned in the account of
    ``ELEVENLABS_API_KEY``. The profile then narrates through ElevenLabs.
    """
    from fastapi import HTTPException

    from ddi_ai.config.loader import ConfigError
    from ddi_ai.models.voice import ATTESTATION_TEXT

    if not attest:
        err.print(
            f"error: --i-attest-own-voice is required: it confirms '{ATTESTATION_TEXT}' Nothing was changed.",
            markup=False, soft_wrap=True,
        )
        raise typer.Exit(EXIT_USAGE)
    voice_id = elevenlabs_voice_id.strip()
    if not _ELEVENLABS_VOICE_ID.fullmatch(voice_id):
        err.print("error: --elevenlabs-voice-id must be 10-64 letters or digits", markup=False)
        raise typer.Exit(EXIT_USAGE)
    try:
        config = _load_config(config_profile)
    except ConfigError as exc:
        err.print(f"error: {exc}", markup=False)
        raise typer.Exit(EXIT_USAGE) from None
    try:
        profile, category = _link_voice(config, voice_profile, voice_id)
    except VoiceSelectionError as exc:
        err.print(f"error: {exc}", markup=False, soft_wrap=True, highlight=False)
        raise typer.Exit(EXIT_USAGE) from None
    except HTTPException as exc:
        err.print(f"refused ({exc.status_code}): {exc.detail}", markup=False, soft_wrap=True, highlight=False)
        raise typer.Exit(EXIT_FAILURE) from None
    except Exception as exc:  # noqa: BLE001 - messages may embed the DB URL; print the type only
        err.print(
            f"could not link the voice ({type(exc).__name__}); check that Postgres is running and migrated",
            markup=False,
        )
        raise typer.Exit(EXIT_FAILURE) from None
    out.print(
        f"linked ElevenLabs voice {voice_id} ({category}) to voice profile '{profile.name}' v{profile.version} "
        f"({profile.id}); status {profile.status}",
        markup=False, soft_wrap=True, highlight=False,
    )
    out.print(
        f"narrate with: ddi voice-apply --voice {profile.name}@{profile.version} --course SLUG",
        markup=False, soft_wrap=True,
    )


def _store_or_exit(state: Store | None, profile: Profile | None) -> Any:
    from ddi_ai.config.loader import ConfigError
    from ddi_ai.orchestrator.state_manager import STATE_STORE_HINT, StateStoreError

    try:
        return _open_store(state, profile)
    except ConfigError as exc:
        err.print(f"error: {exc}")
        raise typer.Exit(EXIT_USAGE) from None
    except StateStoreError as exc:
        err.print(f"run store unavailable: {exc}. {STATE_STORE_HINT}", markup=False)
        raise typer.Exit(EXIT_FAILURE) from None


def _close(store: Any) -> None:
    close = getattr(store, "close", None)
    if callable(close):
        close()


@app.command()
def status(
    run_id: Annotated[str, typer.Argument(help="run id")],
    profile: ProfileOpt = None,
    state: StoreOpt = None,
) -> None:
    """Show the checkpointed state of a run."""
    from ddi_ai.orchestrator.state_manager import STATE_STORE_HINT, StateStoreError

    key = _require_uuid(run_id)
    store = _store_or_exit(state, profile)
    try:
        loaded = store.load(key)
    except StateStoreError as exc:
        err.print(f"run store unavailable: {exc}. {STATE_STORE_HINT}", markup=False)
        raise typer.Exit(EXIT_FAILURE) from None
    finally:
        _close(store)
    if loaded is None:
        err.print(f"no checkpoint found for run {key}")
        raise typer.Exit(EXIT_FAILURE)
    run, run_state = loaded
    completed = run.checkpoint.completed_task_ids if run.checkpoint else []
    table = Table(title=f"Run {run.id}", show_header=False)
    table.add_column("field", style="bold")
    table.add_column("value")
    cap = f" / ${run.cost_cap_usd:.4f}" if run.cost_cap_usd is not None else ""
    for name, value in (
        ("program", run.program_name),
        ("mode", run.mode),
        ("phase", run.phase),
        ("status", run.status),
        ("completed", ", ".join(completed) or "-"),
        ("cost", f"${run.cost_usd:.4f}{cap}"),
        ("started", str(run.started_at or "-")),
        ("updated", str(run.updated_at)),
        ("error", run.error or "-"),
    ):
        table.add_row(name, escape(str(value)))
    out.print(table)
    for key_name in (run_state.get("spec") or {}).get("documents") or []:
        out.print(f"  spec: {key_name}")
    for entry in run.logs[-5:]:
        out.print(escape(f"  [{entry.level}] {entry.message}"), soft_wrap=True)
    if run.status in ("paused", "failed"):
        out.print(f"resume with: ddi resume {run.id}")


def _list_courses() -> None:
    try:
        storage = _get_storage()
        keys = storage.list("courses")
    except Exception as exc:  # noqa: BLE001 - storage misconfiguration is reported, not raised
        err.print(f"course storage unavailable ({type(exc).__name__})")
        raise typer.Exit(EXIT_FAILURE) from None
    table = Table(title="Courses")
    for column in ("slug", "title", "seasons", "lessons", "status"):
        table.add_column(column)
    count = 0
    for key in keys:
        parts = key.split("/")
        if len(parts) != 4 or parts[2] != "spec" or parts[3] != "course.json":
            continue
        count += 1
        try:
            data = json.loads(storage.read_bytes(key))
            seasons = [s for s in data.get("seasons") or [] if isinstance(s, dict)]
            lessons = sum(len(s.get("lessons") or []) for s in seasons)
            table.add_row(
                escape(parts[1]), escape(str(data.get("title", ""))), str(len(seasons)),
                str(lessons), escape(str(data.get("status", ""))),
            )
        except (OSError, ValueError, AttributeError):
            table.add_row(escape(parts[1]), "(unreadable course.json)", "-", "-", "-")
    if count == 0:
        out.print("no courses found")
        return
    out.print(table)


def _list_voices(include_all: bool = False) -> None:
    try:
        profiles = asyncio.run(_fetch_voices(include_all=True) if include_all else _fetch_voices())
    except Exception as exc:  # noqa: BLE001 - messages may embed the DB URL; print the type only
        err.print(f"database unreachable ({type(exc).__name__}); start Postgres and run migrations")
        raise typer.Exit(EXIT_FAILURE) from None
    if not profiles:
        if include_all:
            out.print("no voice profiles")
        else:
            out.print("no active voice profiles (ddi list voices --all shows every status)")
        return
    # One block per profile instead of a wide table: rich shrinks/ellipsizes table columns on
    # narrow terminals, and users need to copy the full id. soft_wrap=True disables wrapping
    # and cropping, so every line is printed verbatim at any width.
    out.print("Voice profiles (all statuses)" if include_all else "Active voice profiles", soft_wrap=True)
    for p in profiles:
        out.print(f"- {p.id}", soft_wrap=True, highlight=False)
        out.print(
            f"    name: {escape(p.name)}   version: {p.version}   status: {escape(str(p.status))}"
            f"   verified_at: {_verified_at(p)}   provider: {escape(str(p.provider))}"
            f"   language: {escape(str(p.language))}   owner: {escape(p.owner_id)}",
            soft_wrap=True,
            highlight=False,
        )
    out.print(
        "use one with: ddi make PROGRAM --voice-profile ID|NAME, "
        "ddi voice-apply --voice NAME --course SLUG, or set voice.default_profile_id",
        soft_wrap=True,
    )
    if include_all:
        out.print("delete one in the web UI (Profiles) or with DELETE /api/voices/ID", soft_wrap=True)


def _verified_at(profile: Any) -> str:
    """When the profile's live verification passed (``-`` when not verified)."""
    verification = getattr(getattr(profile, "consent", None), "verification", None)
    if verification is None or not getattr(verification, "passed", False):
        return "-"
    return verification.verified_at.isoformat(timespec="seconds")


def _list_runs(state: Store | None, profile: Profile | None) -> None:
    from ddi_ai.orchestrator.state_manager import STATE_STORE_HINT, StateStoreError

    store = _store_or_exit(state, profile)
    try:
        runs = [loaded[0] for rid in store.list_run_ids() if (loaded := store.load(rid)) is not None]
    except StateStoreError as exc:
        err.print(f"run store unavailable: {exc}. {STATE_STORE_HINT}", markup=False)
        raise typer.Exit(EXIT_FAILURE) from None
    finally:
        _close(store)
    if not runs:
        out.print("no runs found")
        return
    table = Table(title="Runs")
    for column in ("id", "program", "mode", "phase", "status", "cost", "updated"):
        table.add_column(column)
    for run in sorted(runs, key=lambda r: r.updated_at, reverse=True):
        table.add_row(
            str(run.id), escape(run.program_name), run.mode, run.phase, run.status,
            f"${run.cost_usd:.4f}", run.updated_at.isoformat(timespec="seconds"),
        )
    out.print(table)


@app.command("list")
def list_(
    kind: Annotated[ListKind, typer.Argument(help="courses | voices | runs")],
    profile: ProfileOpt = None,
    state: StoreOpt = None,
    all_: Annotated[
        bool, typer.Option("--all", help="voices: include pending_verification and revoked profiles")
    ] = False,
) -> None:
    """List courses (file storage), voice profiles (database; active only unless --all) or runs."""
    if kind is ListKind.courses:
        _list_courses()
    elif kind is ListKind.voices:
        _list_voices(include_all=all_)
    else:
        _list_runs(state, profile)


# --------------------------------------------------------------- admin

admin_app = typer.Typer(help="Account administration.", no_args_is_help=True)
app.add_typer(admin_app, name="admin")


def _prompt_password() -> str:
    """Hidden password prompt with confirmation (monkeypatched in tests)."""
    return str(typer.prompt("Admin password", hide_input=True, confirmation_prompt=True, err=True))


async def _bootstrap_admin(email: str, password: str, config: Any) -> Any:
    from ddi_ai.accounts.bootstrap import SqlBootstrapStore, bootstrap_admin, load_bootstrap_envelope
    from ddi_ai.accounts.breach import BreachChecker
    from ddi_ai.accounts.mfa import Argon2Hasher
    from ddi_ai.db.session import get_async_engine

    secret = config.secrets.ddi_index_key
    try:
        store = SqlBootstrapStore()
        return await bootstrap_admin(
            email, password, store=store, hasher=Argon2Hasher(),
            envelope=await load_bootstrap_envelope(store, kek=config.secrets.ddi_data_kek),
            index_key=secret.get_secret_value() if secret is not None else None,
            breach=BreachChecker.from_config(config), source="cli",
        )
    finally:
        await get_async_engine().dispose()


@admin_app.command("bootstrap")
def admin_bootstrap(
    email: Annotated[str, typer.Option("--email", help="email address of the first Admin")],
    profile: ProfileOpt = None,
) -> None:
    """Create the first Admin (only when no active Admin exists); prompts for the password."""
    from ddi_ai.accounts import password_policy
    from ddi_ai.accounts.bootstrap import BootstrapRefused
    from ddi_ai.config.loader import ConfigError, load_config

    try:
        config = load_config(profile.value if profile else None)
    except ConfigError as exc:
        err.print(f"error: {exc}")
        raise typer.Exit(EXIT_USAGE) from None
    password = _prompt_password()
    problem = password_policy.check(password)
    if problem is not None:  # before any database work
        err.print(f"refused: {problem.message}", markup=False)
        raise typer.Exit(EXIT_USAGE)
    try:
        result = asyncio.run(_bootstrap_admin(email, password, config))
    except BootstrapRefused as exc:
        err.print(f"refused: {exc}", markup=False)
        raise typer.Exit(EXIT_USAGE if exc.code in ("email_invalid", "password_policy") else EXIT_FAILURE) from None
    except Exception as exc:  # noqa: BLE001 - messages may embed the DB URL or keys; print the type only
        err.print(f"bootstrap failed ({type(exc).__name__}); check the database, migrations and DDI_* keys")
        raise typer.Exit(EXIT_FAILURE) from None
    out.print(f"Admin created: {result.user_id}. Enrol MFA at first sign-in.", highlight=False)


# --------------------------------------------------------------- security

security_app = typer.Typer(help="Security maintenance.", no_args_is_help=True)
app.add_typer(security_app, name="security")


async def _migrate_pii(config: Any, *, dry_run: bool, batch_size: int) -> Any:
    from ddi_ai.db.session import get_async_engine
    from ddi_ai.security.migrate_pii import run_from_config

    try:
        return await run_from_config(config, dry_run=dry_run, batch_size=batch_size)
    finally:
        await get_async_engine().dispose()


@security_app.command("migrate-pii")
def security_migrate_pii(
    dry_run: Annotated[bool, typer.Option("--dry-run", help="only count what would be migrated")] = False,
    batch_size: Annotated[int, typer.Option("--batch-size", min=1, max=10000, help="rows per committed batch")] = 500,
    profile: ProfileOpt = None,
) -> None:
    """Encrypt legacy plaintext PII (emails, voice files, embeddings); prints counts only.

    Run after migrations 0005-0010, verify, then apply 0011. Safe to re-run.
    """
    from ddi_ai.config.loader import ConfigError, load_config
    from ddi_ai.security.crypto import DecryptionError, KeyUnavailableError
    from ddi_ai.security.migrate_pii import PiiMigrationError, format_report

    try:
        config = load_config(profile.value if profile else None)
    except ConfigError as exc:
        err.print(f"error: {exc}")
        raise typer.Exit(EXIT_USAGE) from None
    try:
        report = asyncio.run(_migrate_pii(config, dry_run=dry_run, batch_size=batch_size))
    except (KeyUnavailableError, PiiMigrationError) as exc:  # messages name settings/columns, never values
        err.print(f"refused: {exc}", markup=False)
        raise typer.Exit(EXIT_FAILURE) from None
    except DecryptionError:
        err.print("refused: a stored data key does not unwrap under DDI_DATA_KEK (wrong KEK?)", markup=False)
        raise typer.Exit(EXIT_FAILURE) from None
    except Exception as exc:  # noqa: BLE001 - messages may embed the DB URL, keys or PII; print the type only
        err.print(
            f"migrate-pii failed ({type(exc).__name__}); finished batches are kept, run it again to resume",
            markup=False,
        )
        raise typer.Exit(EXIT_FAILURE) from None
    for line in format_report(report):
        out.print(line, markup=False, highlight=False, soft_wrap=True)
    if not report.dry_run and not report.complete:
        raise typer.Exit(EXIT_FAILURE)


# --------------------------------------------------------------- visuals

visuals_app = typer.Typer(help="Visual-rich lectures.", no_args_is_help=True)
app.add_typer(visuals_app, name="visuals")


def _load_config(profile: Profile | None) -> Any:
    """The app config (monkeypatched in tests)."""
    from ddi_ai.config.loader import load_config

    return load_config(profile.value if profile else None)


def _rerender_pipeline(config: Any, storage: Any) -> Any:
    """The real :class:`~ddi_ai.visuals.rerender.LessonPipeline` (monkeypatched in tests).

    The lesson stages (Diagram_Renderer call, demo recording, MP4 composition under the
    existing narration) come from the generation pipeline's ``visual_rerender_hooks``.
    """
    from ddi_ai.visuals.rerender import RerenderError, build_default_pipeline

    try:
        from ddi_ai.orchestrator.stages import visual_rerender_hooks  # type: ignore[attr-defined]
    except ImportError:
        raise RerenderError(
            "the generation pipeline does not provide visual_rerender_hooks (ddi_ai.orchestrator.stages)"
        ) from None
    from ddi_ai.llm.client import LLMClient

    # One client for the Visual_Planner and the demo re-recorder's off-camera setup planner.
    llm = LLMClient(config)
    return build_default_pipeline(config, storage, visual_rerender_hooks(config, storage, llm=llm), llm=llm)


def _rerender_price(config: Any) -> Any:
    """``(role, prompt tokens, completion tokens) -> USD`` for the --force-scripts estimate."""
    from ddi_ai.visuals.rerender import config_price_fn

    return config_price_fn(config)


def _prompt_confirmation(phrase: str) -> str:
    """Typed confirmation for --force-scripts (EOF / Ctrl+C: nothing typed)."""
    try:
        return str(typer.prompt(f"Type '{phrase}' to start", default="", show_default=False, err=True))
    except typer.Abort:
        return ""


def _print_talk_only(talk_only: Mapping[str, Sequence[str]], *, hint: bool = False) -> None:
    """List the talk-only hands-on lessons whose scripts must be rewritten before demos can be recorded."""
    for slug, ids in talk_only.items():
        if not ids:
            continue
        line = (f"{slug}: {len(ids)} talk-only hands-on lesson(s) with scripts from an older demo policy: "
                f"{', '.join(ids)}")  # fmt: skip
        if hint:
            line += " (they fail the QA demo-presence gate; rewrite them with --force-scripts)"
        out.print(line, markup=False, highlight=False, soft_wrap=True)


def _print_talk_only_declined(talk_only: Mapping[str, Sequence[str]]) -> None:
    from ddi_ai.visuals.rerender import TALK_ONLY_DECLINED

    for slug, ids in talk_only.items():
        if ids:
            err.print(f"{slug}: kept unpublished ({TALK_ONLY_DECLINED}): {', '.join(ids)}",
                      markup=False, soft_wrap=True)  # fmt: skip


def _confirm_talk_only_rewrite(slugs: Sequence[str], profile: Profile | None) -> set[str]:
    """voice-apply: the courses whose talk-only hands-on scripts the operator agreed to rewrite.

    Shows the stale hands-on lessons and :func:`~ddi_ai.visuals.rerender.estimate_force_scripts`,
    then asks for the typed confirmation phrase (no ``--yes``; EOF = declined). Declined lessons
    are kept unpublished by the QA demo-presence gate with the reason printed here.
    """
    from ddi_ai.visuals import rerender as rr

    try:
        storage = _get_storage()
        config = _load_config(profile)
        demo_target = float(config.video.demo_ratio_target)
        talk_only = {s: rr.stale_hands_on_ids(storage, s, demo_target) for s in slugs}
        stale = [s for s, ids in talk_only.items() if ids]
        if not stale:
            return set()
        estimate = rr.estimate_force_scripts(
            storage, stale, demo_target=demo_target, price=_rerender_price(config), hands_on_only=True,
        )
    except Exception as exc:  # noqa: BLE001 - the check is advisory; QA still gates the lessons
        err.print(f"warning: talk-only hands-on check skipped ({type(exc).__name__})", markup=False)
        return set()
    _print_talk_only(talk_only)
    for line in estimate.lines():
        out.print(line, markup=False, highlight=False, soft_wrap=True)
    phrase = rr.confirmation_phrase(stale)
    if rr.confirmed(_prompt_confirmation(phrase), phrase):
        return set(stale)
    _print_talk_only_declined(talk_only)
    return set()


def _rewrite_scripts(slug: str, lesson_ids: Sequence[str], *, profile: Profile | None, state: Store | None) -> int:
    """Rewrite stale scripts through the course's latest run (``resume --from execute --force-scripts``).

    The orchestrator re-synthesises only narration whose text or pacing changed (Req 1.7)
    and enforces the ElevenLabs credit cap (bugfix 2.19).
    """
    chosen = select_course_run(_load_all_runs(state, profile), slug)
    if chosen is None:
        err.print(f"error: no run with a completed SPEC phase for {slug} (see ddi list runs)", markup=False)
        return EXIT_FAILURE
    err.print(f"{slug}: rewriting {len(lesson_ids)} script(s) via run {chosen.id}", markup=False, soft_wrap=True)
    argv = build_resume_argv(
        str(chosen.id), from_phase="execute", lessons=",".join(lesson_ids),
        profile=profile, state=state, force_scripts=True,
    )
    code, _ = _run_orchestrator(argv, yes=False)
    return code


@visuals_app.command("rerender")
def visuals_rerender(
    course: Annotated[list[str], typer.Option(
        "--course", help="course slug, e.g. docker; repeat for several courses")],
    force_scripts: Annotated[bool, typer.Option(
        "--force-scripts",
        help="first rewrite scripts not written under the current demo policy "
        "(shows the cost estimate and asks you to type the course slug(s))")] = False,
    profile: ProfileOpt = None,
    state: StoreOpt = None,
) -> None:
    """Re-render lesson Visuals of existing courses, reusing scripts and narration.

    Lessons with a missing or unreadable script or narration are skipped and flagged
    for human review. Only lessons whose Visual_Plan or render inputs changed, or that
    fail the Visual_Gate, are re-rendered; the rest are reused.
    """
    from ddi_ai.config.loader import ConfigError
    from ddi_ai.llm.errors import LLMAccountError
    from ddi_ai.visuals import rerender as rr

    slugs = list(dict.fromkeys(slugify(c) for c in course))
    try:
        for slug in slugs:
            rr.check_slug(slug)
    except rr.RerenderError as exc:
        err.print(f"error: {exc}", markup=False)
        raise typer.Exit(EXIT_USAGE) from None
    try:
        config = _load_config(profile)
    except ConfigError as exc:
        err.print(f"error: {exc}")
        raise typer.Exit(EXIT_USAGE) from None
    try:
        storage = _get_storage()
        unknown = [s for s in slugs if not rr.course_exists(storage, s)]
    except Exception as exc:  # noqa: BLE001 - storage misconfiguration is reported, not raised
        err.print(f"course storage unavailable ({type(exc).__name__})")
        raise typer.Exit(EXIT_FAILURE) from None
    if unknown:
        err.print(f"error: no such course: {', '.join(unknown)} (see ddi list courses)", markup=False)
        raise typer.Exit(EXIT_FAILURE)
    try:
        pipeline = _rerender_pipeline(config, storage)
    except rr.RerenderError as exc:
        err.print(f"error: {exc}; nothing was changed", markup=False, soft_wrap=True)
        raise typer.Exit(EXIT_FAILURE) from None

    demo_target = float(config.video.demo_ratio_target)
    talk_only = {slug: rr.stale_hands_on_ids(storage, slug, demo_target) for slug in slugs}
    if force_scripts:
        estimate = rr.estimate_force_scripts(
            storage, slugs, demo_target=demo_target, price=_rerender_price(config),
        )
        for line in estimate.lines():
            out.print(line, markup=False, highlight=False, soft_wrap=True)
        _print_talk_only(talk_only)
        phrase = rr.confirmation_phrase(slugs)
        if not rr.confirmed(_prompt_confirmation(phrase), phrase):
            err.print(
                "aborted: confirmation did not match; no scripts, audio or videos were changed",
                markup=False, soft_wrap=True,
            )
            _print_talk_only_declined(talk_only)
            raise typer.Exit(EXIT_ABORTED)
        for slug, ids in estimate.scripts.items():
            if not ids:
                continue
            code = _rewrite_scripts(slug, list(ids), profile=profile, state=state)
            if code != EXIT_OK:
                err.print(f"{slug}: script rewrite stopped (exit {code}); visual re-render not started", markup=False)
                raise typer.Exit(code)
    else:
        _print_talk_only(talk_only, hint=True)

    max_per_beat = int(config.visuals.max_sentences_per_beat)
    worst = EXIT_OK
    for slug in slugs:
        err.print(f"{slug}: re-rendering Visuals", markup=False)
        try:
            result = asyncio.run(rr.rerender_course(storage, slug, pipeline, max_per_beat=max_per_beat))
        except LLMAccountError as exc:
            err.print(f"[bold red]LLM provider account problem: the re-render stopped.[/bold red] {escape(str(exc))}")
            raise typer.Exit(EXIT_FAILURE) from None
        for line in result.lines():
            out.print(line, markup=False, highlight=False, soft_wrap=True)
        out.print(f"  QA report: {rr.report_key(slug)}", markup=False, highlight=False, soft_wrap=True)
        if result.needs_human_review:
            worst = EXIT_FAILURE
    raise typer.Exit(worst)


def main() -> None:
    """The ``luim`` console command (``pyproject.toml`` ``[project.scripts]``).

    ``prog_name`` is fixed so usage lines say ``luim`` however the program was started,
    including through the deprecated ``ddi`` alias (Req 34.2, 34.3).
    """
    app(prog_name="luim")


def run(argv: Sequence[str] | None = None) -> None:
    """Programmatic entry point (``python -m ddi_ai.cli.main``)."""
    app(args=list(argv) if argv is not None else None, prog_name="luim")


if __name__ == "__main__":
    run()
