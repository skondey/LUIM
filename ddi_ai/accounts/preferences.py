"""Per-account Video_Player preferences (paid-access task 16.15; Req 4.3, 4.5-4.7).

The only preference is the playback speed: one of :data:`PLAYBACK_SPEEDS`
(0.75x, 1x, 1.25x). It is stored per account in ``user_preferences``
(migration 0005), so it follows the Learner across reloads, sign-out and
sign-in, and devices (Req 4.3). No row, a NULL value or a value outside the
set reads as :data:`DEFAULT_PLAYBACK_SPEED` (Req 4.1).

A save is one upsert statement: when it fails, the earlier saved value stays
unchanged (Req 4.6). The speed affects Video_Player playback only; nothing
here touches the Pace_Profile, rendered videos or QA durations (Req 4.7).

* :class:`PreferenceStore` - the store protocol the ``/api/me/preferences``
  routes use (``app.state.preference_store``).
* :class:`InMemoryPreferenceStore` - tests and offline use.
* :class:`SqlPreferenceStore` - Postgres ``user_preferences``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

PLAYBACK_SPEEDS: tuple[float, ...] = (0.75, 1.0, 1.25)
DEFAULT_PLAYBACK_SPEED = 1.0


@dataclass(frozen=True)
class Preferences:
    playback_speed: float = DEFAULT_PLAYBACK_SPEED


def is_allowed_speed(value: object) -> bool:
    """True for exactly 0.75, 1 or 1.25 (numbers only; booleans are not speeds)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return False
    try:
        return float(value) in PLAYBACK_SPEEDS
    except (ValueError, OverflowError):
        return False


def normalise_speed(value: object) -> float:
    """A stored value as an offered speed; missing or unknown values are 1x (Req 4.1)."""
    return float(value) if is_allowed_speed(value) else DEFAULT_PLAYBACK_SPEED  # type: ignore[arg-type]


def _check_speed(speed: object) -> float:
    if not is_allowed_speed(speed):
        raise ValueError("playback_speed must be one of 0.75, 1, 1.25")
    return float(speed)  # type: ignore[arg-type]


class PreferenceStore(Protocol):
    async def get(self, user_id: str) -> Preferences:
        """The account's preferences; defaults when nothing is saved."""
        ...

    async def set_playback_speed(self, user_id: str, speed: float) -> Preferences:
        """Save ``speed`` (replacing any earlier value) and return the saved preferences."""
        ...


class InMemoryPreferenceStore:
    def __init__(self) -> None:
        self.speeds: dict[str, float] = {}

    async def get(self, user_id: str) -> Preferences:
        return Preferences(playback_speed=normalise_speed(self.speeds.get(str(user_id))))

    async def set_playback_speed(self, user_id: str, speed: float) -> Preferences:
        value = _check_speed(speed)
        self.speeds[str(user_id)] = value
        return Preferences(playback_speed=value)


class SqlPreferenceStore:
    """Postgres ``user_preferences`` (migration 0005); one statement per call."""

    def __init__(self, sessionmaker: Callable[[], Any] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    @staticmethod
    def _table() -> Any:
        from ddi_ai.db.tables import UserPreference

        return UserPreference.__table__

    async def get(self, user_id: str) -> Preferences:
        from sqlalchemy import select

        try:
            uid = uuid.UUID(str(user_id))
        except ValueError:
            return Preferences()  # not a stored account (e.g. the local dev user)
        t = self._table()
        async with self._maker()() as session:
            value = (await session.execute(select(t.c.playback_speed).where(t.c.user_id == uid))).scalar_one_or_none()
        return Preferences(playback_speed=normalise_speed(value))

    async def set_playback_speed(self, user_id: str, speed: float) -> Preferences:
        from sqlalchemy import func
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        value = _check_speed(speed)
        uid = uuid.UUID(str(user_id))  # ValueError: not a stored account
        t = self._table()
        stmt = pg_insert(t).values(user_id=uid, playback_speed=Decimal(f"{value:.2f}"), updated_at=func.now())
        stmt = stmt.on_conflict_do_update(
            index_elements=[t.c.user_id],
            set_={"playback_speed": stmt.excluded.playback_speed, "updated_at": func.now()},
        )
        async with self._maker()() as session:
            try:
                await session.execute(stmt)
                await session.commit()
            except Exception:
                await session.rollback()  # the earlier saved value stays (Req 4.6)
                raise
        return Preferences(playback_speed=value)


__all__ = [
    "DEFAULT_PLAYBACK_SPEED",
    "PLAYBACK_SPEEDS",
    "InMemoryPreferenceStore",
    "PreferenceStore",
    "Preferences",
    "SqlPreferenceStore",
    "is_allowed_speed",
    "normalise_speed",
]
