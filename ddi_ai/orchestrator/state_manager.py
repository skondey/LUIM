"""Checkpoint persistence for orchestrator runs (task 4.2, Req 1.4 / 2.9).

A checkpoint is the whole :class:`GenerationRun` serialized with
``GenerationRun.to_json()``. The run carries a :class:`Checkpoint` holding

* ``phase``: the run's phase when the snapshot was taken (the last completed
  phase after a normal save, the failing phase after a failure),
* ``completed_task_ids``: the phases that finished, in order,
* ``state``: the JSON-safe phase-output dict (``PhaseContext.state``).

One key per run, written with a single ``SET`` so a reader never sees a
half-written checkpoint. Only run metadata and phase outputs are stored; config
(and therefore secrets) is never part of a checkpoint. Handlers must not put
secrets into ``state``.

Two implementations:

* :class:`InMemoryStateManager`: process-local, used by tests and as the
  agent's default.
* :class:`RedisStateManager`: Redis-backed, used by the CLI.

What a real crash leaves behind: the agent saves after every completed phase,
so a killed process leaves the checkpoint of the last phase that finished.
Work done inside the phase that was running is lost and that phase re-runs on
resume.
"""

from __future__ import annotations

import copy
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from pydantic import ValidationError

from ddi_ai.compat.legacy_names import RUN_KEY_PREFIX
from ddi_ai.models.base import utc_now
from ddi_ai.models.run import Checkpoint, GenerationRun
from ddi_ai.utils.urls import mask_url

if TYPE_CHECKING:  # pragma: no cover
    import redis

DEFAULT_KEY_PREFIX = RUN_KEY_PREFIX
DEFAULT_SOCKET_TIMEOUT_SECONDS = 3.0


class StateStoreError(Exception):
    """The checkpoint store is unreachable or returned unusable data."""


# Printed by the CLIs next to a StateStoreError.
STATE_STORE_HINT = (
    "Start Docker Desktop and run `docker compose up -d`, or pass `--state memory` "
    "(not resumable across processes)."
)


def _run_key(run_id: UUID | str) -> str:
    try:
        return str(UUID(str(run_id)))
    except ValueError as exc:
        raise StateStoreError(f"invalid run id: {run_id!r}") from exc


class StateManager(ABC):
    """Save and load run checkpoints."""

    def save(
        self,
        run: GenerationRun,
        state: dict[str, Any],
        *,
        completed: Iterable[str] = (),
        now: datetime | None = None,
    ) -> Checkpoint:
        """Attach a fresh :class:`Checkpoint` to ``run`` and persist the run.

        Raises :class:`StateStoreError` if ``state`` is not JSON-safe or the
        store fails.
        """
        if run.id is None:
            raise StateStoreError("cannot checkpoint a run without an id")
        try:
            checkpoint = Checkpoint(
                run_id=run.id,
                phase=run.phase,
                completed_task_ids=list(completed),
                state=copy.deepcopy(state),
                created_at=now or utc_now(),
            )
        except ValidationError as exc:
            raise StateStoreError(f"run state cannot be checkpointed: {exc}") from exc
        run.checkpoint = checkpoint
        self._write(_run_key(run.id), run.to_json(indent=None))
        return checkpoint

    def load(self, run_id: UUID | str) -> tuple[GenerationRun, dict[str, Any]] | None:
        """Return ``(run, state)`` for ``run_id``, or ``None`` if unknown."""
        key = _run_key(run_id)
        payload = self._read(key)
        if payload is None:
            return None
        try:
            run = GenerationRun.from_json(payload)
        except ValidationError as exc:
            raise StateStoreError(f"checkpoint for run {key} is corrupt: {exc}") from exc
        state = copy.deepcopy(dict(run.checkpoint.state)) if run.checkpoint else {}
        return run, state

    @abstractmethod
    def delete(self, run_id: UUID | str) -> bool:
        """Remove a run's checkpoint. Returns True if something was deleted."""

    @abstractmethod
    def list_run_ids(self) -> list[UUID]:
        """All run ids that have a checkpoint, sorted."""

    @abstractmethod
    def _write(self, key: str, payload: str) -> None: ...

    @abstractmethod
    def _read(self, key: str) -> str | bytes | None: ...


class InMemoryStateManager(StateManager):
    """Stores serialized JSON so loaded runs never alias live objects."""

    def __init__(self) -> None:
        self._data: dict[str, str] = {}
        self._lock = threading.Lock()

    def _write(self, key: str, payload: str) -> None:
        with self._lock:
            self._data[key] = payload

    def _read(self, key: str) -> str | None:
        with self._lock:
            return self._data.get(key)

    def delete(self, run_id: UUID | str) -> bool:
        with self._lock:
            return self._data.pop(_run_key(run_id), None) is not None

    def list_run_ids(self) -> list[UUID]:
        with self._lock:
            return sorted(UUID(k) for k in self._data)


def _escape_glob(text: str) -> str:
    return "".join(f"\\{c}" if c in "*?[]\\" else c for c in text)


class RedisStateManager(StateManager):
    """One Redis string per run at ``<key_prefix><run_id>``.

    Args:
        client: an existing ``redis.Redis`` client. Mutually exclusive with ``url``.
        url: Redis URL (``config.redis.url``). The client gets short socket
            timeouts so an unreachable server fails fast.
        key_prefix: namespace for run keys.
        ttl_seconds: optional expiry for checkpoints (refreshed on every save).
    """

    def __init__(
        self,
        client: redis.Redis | None = None,
        *,
        url: str | None = None,
        key_prefix: str = DEFAULT_KEY_PREFIX,
        ttl_seconds: int | None = None,
        socket_timeout: float = DEFAULT_SOCKET_TIMEOUT_SECONDS,
    ) -> None:
        if (client is None) == (url is None):
            raise ValueError("pass exactly one of client or url")
        if ttl_seconds is not None and ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if not key_prefix:
            raise ValueError("key_prefix must not be empty")
        self._display = mask_url(url) if url else "redis client"
        if client is None:
            import redis as redis_lib

            client = redis_lib.Redis.from_url(
                url,
                socket_timeout=socket_timeout,
                socket_connect_timeout=socket_timeout,
            )
        self.client = client
        self.key_prefix = key_prefix
        self.ttl_seconds = ttl_seconds

    # -- helpers ---------------------------------------------------------

    def _errors(self) -> tuple[type[BaseException], ...]:
        from redis.exceptions import RedisError

        return (RedisError, OSError)

    def _fail(self, action: str, exc: BaseException) -> StateStoreError:
        # Exception text can include the URL; mask it defensively.
        return StateStoreError(f"Redis {action} failed ({self._display}): {type(exc).__name__}")

    def _full(self, key: str) -> str:
        return f"{self.key_prefix}{key}"

    def ping(self) -> None:
        """Raise :class:`StateStoreError` if Redis is unreachable."""
        try:
            self.client.ping()
        except self._errors() as exc:
            raise StateStoreError(
                f"cannot reach Redis at {self._display} ({type(exc).__name__})"
            ) from exc

    # -- StateManager ----------------------------------------------------

    def _write(self, key: str, payload: str) -> None:
        try:
            # A single SET (with optional EX) is atomic.
            self.client.set(self._full(key), payload, ex=self.ttl_seconds)
        except self._errors() as exc:
            raise self._fail("write", exc) from exc

    def _read(self, key: str) -> str | bytes | None:
        try:
            return self.client.get(self._full(key))
        except self._errors() as exc:
            raise self._fail("read", exc) from exc

    def delete(self, run_id: UUID | str) -> bool:
        try:
            return bool(self.client.delete(self._full(_run_key(run_id))))
        except self._errors() as exc:
            raise self._fail("delete", exc) from exc

    def list_run_ids(self) -> list[UUID]:
        ids: list[UUID] = []
        try:
            for raw in self.client.scan_iter(match=_escape_glob(self.key_prefix) + "*"):
                key = raw.decode() if isinstance(raw, bytes) else str(raw)
                try:
                    ids.append(UUID(key[len(self.key_prefix):]))
                except ValueError:
                    continue  # foreign key under our prefix
        except self._errors() as exc:
            raise self._fail("scan", exc) from exc
        return sorted(ids)

    def close(self) -> None:
        try:
            self.client.close()
        except self._errors():
            pass


__all__ = [
    "DEFAULT_KEY_PREFIX",
    "InMemoryStateManager",
    "RedisStateManager",
    "StateManager",
    "STATE_STORE_HINT",
    "StateStoreError",
]
