"""Run demo commands in a sandbox and record them as an asciinema v2 cast (task 17.1; Req 4.3).

Demos show **real** output. Every command runs inside the lesson sandbox via
:meth:`SandboxManager.exec`; stdout, stderr, exit code and duration are
captured and the ``.cast`` file is written from that capture. Nothing is
invented: a failing command keeps its real (possibly empty) output and exit
code, is flagged, and by default stops the run (later commands are marked
``skipped``, not faked). The lesson is then flagged for review.

Cast format (asciinema v2, https://docs.asciinema.org/manual/asciicast/v2/)::

    {"version": 2, "width": 100, "height": 30, "timestamp": 1736935200, "env": {...}}
    [0.0, "o", "$ "]
    [0.535, "o", "e"]
    ...

* The prompt and the command are *typed* (one event per character), which is
  presentation only; the command text itself is exactly what ran.
* The output is written in one event when the command finished. The wait
  before it is the real duration, capped at ``max_wait_seconds`` so a slow
  ``docker pull`` does not leave minutes of dead air (the real duration stays
  in :class:`CommandCapture`).
* stdout is shown before stderr (exec returns them separately, so their real
  interleaving is unknown).
* Secrets-looking values (``API_KEY=...``, bearer tokens, private keys,
  known token formats, URL passwords) are replaced by ``[REDACTED]`` in the
  typed command, the output and the header env.

Each command runs in its own ``sh -c``. The working directory is carried over
between commands (so ``cd app`` works); exported variables are not.

Optional real PTY recording (``asciinema rec`` inside the container) can be
added later behind the same :class:`TerminalRecording` result.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from ddi_ai.sandbox.backend import SandboxBackendError
from ddi_ai.sandbox.manager import SandboxManager
from ddi_ai.sandbox.models import SandboxHandle

logger = logging.getLogger(__name__)

CAST_VERSION = 2
DEFAULT_WIDTH = 100
DEFAULT_HEIGHT = 30
PROMPT = "$ "
DEFAULT_TYPING_DELAY = 0.035  # seconds per typed character
MAX_TYPING_SECONDS = 4.0  # long commands are typed faster
PRE_COMMAND_PAUSE = 0.5
POST_OUTPUT_PAUSE = 0.4
MIN_OUTPUT_WAIT = 0.05
DEFAULT_MAX_WAIT = 3.0
DEFAULT_COMMAND_TIMEOUT = 60.0
MAX_COMMAND_CHARS = 2000
MAX_OUTPUT_CHARS = 20_000  # per stream
CWD_FILE = "/tmp/.ddi_demo_cwd"
REDACTED = "[REDACTED]"
CAST_ENV = {"SHELL": "/bin/sh", "TERM": "xterm-256color"}

Clock = Callable[[], datetime]


class DemoExecutionError(RuntimeError):
    """The demo could not be recorded at all (bad input, not a single command)."""


# ================================================================ redaction

_SECRET_NAME = (
    r"[A-Za-z0-9_.-]*(?:SECRET|TOKEN|PASSWORD|PASSWD|API[_-]?KEY|ACCESS[_-]?KEY|PRIVATE[_-]?KEY|"
    r"CREDENTIALS?|CLIENT[_-]?SECRET)[A-Za-z0-9_.-]*"
)
_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    # PEM private keys (whole block, or to the end when cut off)
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)"),
        REDACTED,
    ),
    # scheme://user:password@host
    (re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+):([^/\s@]+)@"), rf"\1:{REDACTED}@"),
    # NAME=value / NAME: value / "name": "value" for secret-looking names
    (
        re.compile(rf"(?i)(\b{_SECRET_NAME}[\"']?)(\s*[=:]\s*)(\"[^\"\n]*\"|'[^'\n]*'|[^\s\"',;]+)"),
        rf"\1\2{REDACTED}",
    ),
    # --password value / --token=value
    (
        re.compile(r"(?i)(--(?:password|passwd|token|secret|api-key|access-key)[ =])(\S+)"),
        rf"\1{REDACTED}",
    ),
    # Authorization headers
    (re.compile(r"(?i)(\bAuthorization\s*:\s*(?:Bearer|Basic|Token)\s+)[^\s\"']+"), rf"\1{REDACTED}"),
    (re.compile(r"\b(Bearer)\s+[A-Za-z0-9._~+/=-]{16,}"), rf"\1 {REDACTED}"),
    # Well-known token shapes
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), REDACTED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), REDACTED),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), REDACTED),
    (re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"), REDACTED),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), REDACTED),
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}\b"), REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), REDACTED),  # JWT
)
_SECRET_ENV_NAME = re.compile(rf"(?i)^{_SECRET_NAME}$")


def redact(text: str) -> str:
    """Replace secrets-looking values with ``[REDACTED]`` (simple patterns, not a guarantee)."""
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


def redact_env(env: Mapping[str, str]) -> dict[str, str]:
    """Env for the cast header: secret-named variables blanked, other values pattern-redacted."""
    return {k: (REDACTED if _SECRET_ENV_NAME.match(k) else redact(str(v))) for k, v in env.items()}


# ================================================================ cast file


class CastWriter:
    """Builds an asciinema v2 cast. Event times must not go backwards."""

    def __init__(
        self,
        *,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
        timestamp: int,
        env: Mapping[str, str] | None = None,
        title: str | None = None,
    ) -> None:
        self.header: dict[str, Any] = {
            "version": CAST_VERSION,
            "width": int(width),
            "height": int(height),
            "timestamp": int(timestamp),
            "env": redact_env(env if env is not None else CAST_ENV),
        }
        if title:
            self.header["title"] = redact(title)[:200]
        self.events: list[tuple[float, str, str]] = []

    def output(self, t: float, data: str) -> None:
        if not data:
            return
        t = round(max(0.0, t), 6)
        if self.events and t < self.events[-1][0]:
            raise ValueError(f"cast event at {t}s is before the previous event at {self.events[-1][0]}s")
        self.events.append((t, "o", data))

    @property
    def duration(self) -> float:
        return self.events[-1][0] if self.events else 0.0

    def dumps(self) -> str:
        lines = [json.dumps(self.header, ensure_ascii=False)]
        lines += [json.dumps([t, kind, data], ensure_ascii=False) for t, kind, data in self.events]
        return "\n".join(lines) + "\n"


def parse_cast(text: str) -> tuple[dict[str, Any], list[tuple[float, str, str]]]:
    """Parse and check a v2 cast: header fields, ``[time, "o", data]`` events, non-decreasing times.

    Raises ``ValueError`` when the file is not a valid cast.
    """
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise ValueError("empty cast")
    header = json.loads(lines[0])
    if not isinstance(header, dict) or header.get("version") != CAST_VERSION:
        raise ValueError("cast header must be an object with version 2")
    for key in ("width", "height"):
        if not isinstance(header.get(key), int) or header[key] <= 0:
            raise ValueError(f"cast header {key} must be a positive integer")
    events: list[tuple[float, str, str]] = []
    last = 0.0
    for n, line in enumerate(lines[1:], 2):
        event = json.loads(line)
        if (
            not isinstance(event, list)
            or len(event) != 3
            or not isinstance(event[0], (int, float))
            or event[1] not in ("o", "i", "m", "r")
            or not isinstance(event[2], str)
        ):
            raise ValueError(f"line {n}: not a [time, code, data] event")
        if event[0] < last:
            raise ValueError(f"line {n}: event time {event[0]} goes backwards")
        last = float(event[0])
        events.append((last, event[1], event[2]))
    return header, events


# ================================================================ capture


@dataclass
class CommandCapture:
    """One command as it really ran, with its position in the cast (seconds)."""

    index: int
    command: str  # redacted, as shown in the cast
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    duration_seconds: float = 0.0  # real wall time of the exec
    timed_out: bool = False
    error: str | None = None  # the exec itself failed (backend error)
    skipped: bool = False  # not run because an earlier command failed
    truncated: bool = False
    cast_start: float = 0.0  # typing begins
    cast_typed: float = 0.0  # Enter pressed
    cast_output: float = 0.0  # output appears
    cast_end: float = 0.0  # next prompt shown

    @property
    def failed(self) -> bool:
        if self.skipped:
            return False
        return self.error is not None or self.timed_out or self.exit_code != 0

    @property
    def status(self) -> str:
        if self.skipped:
            return "skipped"
        if self.timed_out:
            return "timed_out"
        if self.error is not None:
            return "error"
        return "ok" if self.exit_code == 0 else "failed"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.update(failed=self.failed, status=self.status)
        return data


@dataclass
class TerminalRecording:
    cast: str
    commands: list[CommandCapture]
    width: int = DEFAULT_WIDTH
    height: int = DEFAULT_HEIGHT
    duration_seconds: float = 0.0
    warnings: list[str] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return any(c.failed for c in self.commands)

    @property
    def review_reasons(self) -> list[str]:
        reasons: list[str] = []
        for c in self.commands:
            if c.failed:
                detail = c.error or ("timed out" if c.timed_out else f"exit code {c.exit_code}")
                reasons.append(f"command {c.index + 1} `{c.command}` failed ({detail})")
            elif c.skipped:
                reasons.append(f"command {c.index + 1} `{c.command}` not run (an earlier command failed)")
        return reasons


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _terminal_text(text: str) -> str:
    """Line endings for a terminal (``\\r\\n``)."""
    return text.replace("\r\n", "\n").replace("\n", "\r\n")


def _cap(text: str) -> tuple[str, bool]:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text, False
    return text[:MAX_OUTPUT_CHARS], True


def wrap_command(command: str) -> str:
    """Run ``command`` in the working directory left by the previous command, then save the new one."""
    return (
        f'cd "$(cat {CWD_FILE} 2>/dev/null || pwd)" 2>/dev/null\n'
        f"{command}\n"
        "__ddi_rc=$?\n"
        f"pwd > {CWD_FILE} 2>/dev/null\n"
        "exit $__ddi_rc"
    )


def clean_commands(commands: Sequence[str]) -> list[str]:
    out = [c.strip() for c in commands if c and c.strip()]
    if not out:
        raise DemoExecutionError("no commands to record")
    too_long = [c[:40] for c in out if len(c) > MAX_COMMAND_CHARS]
    if too_long:
        raise DemoExecutionError(f"commands longer than {MAX_COMMAND_CHARS} characters: {too_long}")
    return out


class DemoExecutor:
    """Executes commands in a running sandbox and writes the cast from the real output.

    Synchronous (like :class:`SandboxManager`); call through ``asyncio.to_thread``
    from async code.
    """

    def __init__(
        self,
        manager: SandboxManager,
        *,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
        typing_delay: float = DEFAULT_TYPING_DELAY,
        max_wait_seconds: float = DEFAULT_MAX_WAIT,
        command_timeout: float = DEFAULT_COMMAND_TIMEOUT,
        stop_on_failure: bool = True,
        clock: Clock = _utc_now,
        product_name: str | None = None,
    ) -> None:
        if typing_delay < 0 or max_wait_seconds <= 0 or command_timeout <= 0:
            raise ValueError("typing_delay must be >= 0; max_wait_seconds and command_timeout > 0")
        # Product_Name for the truncation notice (Req 1.9). None: the Default_Branding name.
        self.product_name = product_name
        self.manager = manager
        self.width = width
        self.height = height
        self.typing_delay = typing_delay
        self.max_wait_seconds = max_wait_seconds
        self.command_timeout = command_timeout
        self.stop_on_failure = stop_on_failure
        self.clock = clock

    def _product_name(self) -> str:
        """The name in the truncation notice: the run's Product_Name, else the Default_Branding's."""
        if self.product_name is not None:
            return self.product_name
        from ddi_ai.branding.render import default_render_snapshot  # lazy: avoids an import cycle

        return str(default_render_snapshot()["product_name"])

    def record(
        self, handle: SandboxHandle, commands: Sequence[str], *, title: str | None = None
    ) -> TerminalRecording:
        """Run ``commands`` one after another and return the cast plus per-command captures."""
        cmds = clean_commands(commands)
        writer = CastWriter(
            width=self.width, height=self.height, timestamp=int(self.clock().timestamp()), title=title
        )
        captures: list[CommandCapture] = []
        t = 0.0
        writer.output(t, PROMPT)
        stopped = False
        for index, command in enumerate(cmds):
            shown = redact(command)
            if stopped:
                captures.append(
                    CommandCapture(index, shown, skipped=True, cast_start=t, cast_typed=t, cast_output=t, cast_end=t)
                )
                continue
            capture = CommandCapture(index, shown)
            t += PRE_COMMAND_PAUSE
            capture.cast_start = round(t, 6)
            delay = min(self.typing_delay, MAX_TYPING_SECONDS / max(1, len(shown)))
            for ch in _terminal_text(shown):
                writer.output(t, ch)
                t += delay
            writer.output(t, "\r\n")
            capture.cast_typed = round(t, 6)

            self._run(handle, command, capture)

            t += min(self.max_wait_seconds, max(MIN_OUTPUT_WAIT, capture.duration_seconds))
            capture.cast_output = round(t, 6)
            output = capture.stdout + capture.stderr
            if output:
                if not output.endswith("\n"):
                    output += "\n"
                if capture.truncated:
                    output += f"[output truncated by {self._product_name()}]\n"
                writer.output(t, _terminal_text(output))
            t += POST_OUTPUT_PAUSE
            writer.output(t, PROMPT)
            capture.cast_end = round(t, 6)
            captures.append(capture)
            if capture.failed:
                logger.warning("demo command %d failed in sandbox %s: %s", index + 1, handle.sandbox_id, capture.status)
                stopped = self.stop_on_failure
        recording = TerminalRecording(
            cast=writer.dumps(),
            commands=captures,
            width=self.width,
            height=self.height,
            duration_seconds=writer.duration,
        )
        return recording

    def _run(self, handle: SandboxHandle, command: str, capture: CommandCapture) -> None:
        try:
            run = self.manager.exec(handle, wrap_command(command), timeout=self.command_timeout)
        except (SandboxBackendError, ValueError) as exc:
            capture.error = redact(f"{type(exc).__name__}: {exc}")[:500]
            return
        stdout, cut_out = _cap(redact(run.stdout or ""))
        stderr, cut_err = _cap(redact(run.stderr or ""))
        capture.stdout, capture.stderr = stdout, stderr
        capture.truncated = cut_out or cut_err
        capture.exit_code = run.exit_code
        capture.duration_seconds = round(max(0.0, float(run.duration_seconds)), 3)
        capture.timed_out = bool(run.timed_out)


def dump_cast(header: Mapping[str, Any], events: Sequence[tuple[float, str, str]]) -> str:
    """A v2 cast from an (already redacted) header and events."""
    lines = [json.dumps(dict(header), ensure_ascii=False)]
    lines += [json.dumps([round(t, 6), kind, data], ensure_ascii=False) for t, kind, data in events]
    return "\n".join(lines) + "\n"


def split_recording(
    recording: TerminalRecording, counts: Sequence[int]
) -> list[tuple[str | None, list[CommandCapture]]]:
    """Cut one recorded session into consecutive per-section casts.

    ``counts`` is the number of commands of each section, in recording order
    (they must add up to the recorded commands). Each section cast starts with
    the prompt at 0 s and holds exactly the events of its own commands (the
    typed command, its real output and the next prompt) shifted to start there;
    no event data is changed, added or dropped. Captures are returned with
    cast times rebased to their section cast. A section without commands gets
    ``None``; a section whose commands were all skipped gets a prompt-only cast.
    """
    if any(n < 0 for n in counts) or sum(counts) != len(recording.commands):
        raise ValueError(f"section command counts {list(counts)} do not add up to {len(recording.commands)}")
    header, events = parse_cast(recording.cast)
    out: list[tuple[str | None, list[CommandCapture]]] = []
    pos = 0
    offset = 0.0  # cast_end of the last command that ran before this section (its prompt event)
    for n in counts:
        caps = recording.commands[pos : pos + n]
        pos += n
        if n == 0:
            out.append((None, []))
            continue
        ran = [c for c in caps if not c.skipped]
        if not ran:
            rebased = [replace(c, cast_start=0.0, cast_typed=0.0, cast_output=0.0, cast_end=0.0) for c in caps]
            out.append((dump_cast(header, [(0.0, "o", PROMPT)]), rebased))
            continue
        end = ran[-1].cast_end
        body = [(t - offset, kind, data) for t, kind, data in events if offset < t <= end]
        cast = dump_cast(header, [(0.0, "o", PROMPT), *body])
        last = round(end - offset, 6)
        rebased = []
        for c in caps:
            if c.skipped:
                rebased.append(replace(c, cast_start=last, cast_typed=last, cast_output=last, cast_end=last))
            else:
                rebased.append(
                    replace(
                        c,
                        cast_start=round(c.cast_start - offset, 6),
                        cast_typed=round(c.cast_typed - offset, 6),
                        cast_output=round(c.cast_output - offset, 6),
                        cast_end=round(c.cast_end - offset, 6),
                    )
                )
        out.append((cast, rebased))
        offset = end
    return out


__all__ = [
    "CAST_VERSION",
    "CastWriter",
    "CommandCapture",
    "DemoExecutionError",
    "DemoExecutor",
    "PROMPT",
    "REDACTED",
    "TerminalRecording",
    "clean_commands",
    "dump_cast",
    "parse_cast",
    "redact",
    "redact_env",
    "split_recording",
    "wrap_command",
]
