"""Generation run state: the resumable run log (Req 1.4, Req 2).

``GenerationRun`` mirrors the ``generation_runs`` table. ``logs`` is carried in
the domain model for convenience; persistence of log entries is decided by the
run repository (task 3.2).

Free-form payloads (``params``, ``Checkpoint.state``, ``LogEntry.data``) are
typed as JSON values so they always survive a JSON round-trip.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, JsonValue, model_validator

from ddi_ai.models.base import DomainModel, NonEmptyStr, find_duplicates, utc_now

# Must equal ddi_ai.db.tables RUN_MODES / RUN_PHASES / RUN_STATUSES (asserted in tests).
RunMode = Literal["auto", "review", "plan-only"]
RunPhase = Literal["understand", "scope_check", "voice_check", "spec", "execute", "verify", "deliver"]
RunStatus = Literal["queued", "running", "paused", "completed", "failed", "cancelled"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})

# Run-log entries at WARNING+ are mirrored here (GenerationRun.log) so they reach the console.
_console = logging.getLogger("ddi_ai.orchestrator")
_LEVELS: dict[str, int] = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}

# Matches Numeric(12, 4) in the generation_runs table.
Money = Annotated[Decimal, Field(max_digits=12, decimal_places=4)]


class LogEntry(DomainModel):
    timestamp: AwareDatetime = Field(default_factory=utc_now)
    level: LogLevel = "INFO"
    phase: RunPhase | None = None
    task_id: str | None = None
    message: NonEmptyStr
    data: dict[str, JsonValue] = Field(default_factory=dict)


class Checkpoint(DomainModel):
    """Snapshot that lets a crashed run resume where it stopped (Req 1.4)."""

    run_id: UUID
    phase: RunPhase
    completed_task_ids: list[NonEmptyStr] = Field(default_factory=list)
    current_task_id: str | None = None
    state: dict[str, JsonValue] = Field(default_factory=dict)
    created_at: AwareDatetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _tasks(self) -> Checkpoint:
        dupes = find_duplicates(self.completed_task_ids)
        if dupes:
            raise ValueError(f"duplicate completed task ids: {dupes}")
        if self.current_task_id is not None and self.current_task_id in self.completed_task_ids:
            raise ValueError("current_task_id is already marked completed")
        return self


class GenerationRun(DomainModel):
    id: UUID | None = None
    course_id: UUID | None = None  # a run can exist before its course row
    program_name: NonEmptyStr = Field(max_length=255)
    mode: RunMode = "auto"
    phase: RunPhase = "understand"
    status: RunStatus = "queued"
    params: dict[str, JsonValue] = Field(default_factory=dict)
    checkpoint: Checkpoint | None = None
    logs: list[LogEntry] = Field(default_factory=list)
    error: str | None = None
    cost_usd: Money = Field(default=Decimal("0"), ge=0)
    cost_cap_usd: Annotated[Money, Field(gt=0)] | None = None
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None
    # Render_Branding_Snapshot (Req 27.1): recorded once when the run starts. None for runs created
    # before migration 0012, which render with the Default_Branding (Req 32.4). Run-storage keys and
    # Org/Default values only; see ddi_ai.branding.render.
    render_branding_snapshot: dict[str, JsonValue] | None = None
    created_at: AwareDatetime = Field(default_factory=utc_now)
    updated_at: AwareDatetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _rules(self) -> GenerationRun:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must not be before created_at")
        if self.status != "queued" and self.status != "cancelled" and self.started_at is None:
            raise ValueError(f"a {self.status} run must have started_at")
        if self.status in TERMINAL_STATUSES:
            if self.finished_at is None:
                raise ValueError(f"a {self.status} run must have finished_at")
        elif self.finished_at is not None:
            raise ValueError(f"a {self.status} run cannot have finished_at")
        if self.started_at and self.finished_at and self.finished_at < self.started_at:
            raise ValueError("finished_at must not be before started_at")
        if (
            self.checkpoint is not None
            and self.id is not None
            and self.checkpoint.run_id != self.id
        ):
            raise ValueError("checkpoint belongs to a different run")
        return self

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    @property
    def over_budget(self) -> bool:
        return self.cost_cap_usd is not None and self.cost_usd > self.cost_cap_usd

    def log(self, message: str, *, level: LogLevel = "INFO", echo: bool = True, **data: JsonValue) -> LogEntry:
        """Append a log entry tagged with the current phase and return it.

        WARNING and above are also emitted on the ``ddi_ai.orchestrator`` Python
        logger so CLI users see skips and failures on the console, not only in the
        run log. Pass ``echo=False`` when the caller logs the event itself.
        """
        entry = LogEntry(level=level, phase=self.phase, message=message, data=data)
        self.logs.append(entry)
        if echo and _LEVELS[level] >= logging.WARNING:
            _console.log(_LEVELS[level], "[%s] %s", self.phase, message)
        return entry
