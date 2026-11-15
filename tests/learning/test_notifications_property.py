"""Task 5.3: Property 25, Notifications selection (design Part E, Correctness Properties).

Generated inputs: a current time in UTC or a fixed-offset zone and up to 60 valid
``GenerationRun`` values with unique ids (a few without an id), owners (the caller, another user,
none, a non-string id), every status and mode, checkpoint phases with or without ``spec``, and
status-change times on a coarse hourly grid (so ties are common), on random seconds, and on the
window edges (exactly 168 hours back, one second either side, one second in the future). Half of
the runs use "crowded" draws that are mostly the caller's notifiable runs, so the 20-item cap is
reached often.

The oracle is written from Req 20.5: keep the caller's runs that have an id and are completed,
failed, or awaiting approval (review mode, paused, ``spec`` phase completed), whose status
changed in ``[now - 168 h, now]``; order newest change first, ties by run id; keep 20.

**Validates: Requirements 20.5**
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone, tzinfo
from uuid import UUID

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.learning.notifications import select_notifications
from ddi_ai.models.run import Checkpoint, GenerationRun

OWNER = "user-1"
WINDOW = timedelta(hours=168)
LIMIT = 20

PHASES = ("understand", "scope_check", "voice_check", "spec", "execute", "verify", "deliver")
MODES = ("auto", "review", "plan-only")
ALL_STATUSES = ("queued", "running", "paused", "completed", "failed", "cancelled")
CROWDED_STATUSES = ("completed", "failed", "paused", "completed", "failed")
ALL_OWNERS: tuple[object, ...] = (OWNER, "user-2", None, 123)
CROWDED_OWNERS: tuple[object, ...] = (OWNER, OWNER, OWNER, "user-2")
ZONES: tuple[tzinfo, ...] = (
    UTC,
    timezone(timedelta(hours=5, minutes=30)),
    timezone(timedelta(hours=-8)),
)

change_offsets = st.one_of(
    st.sampled_from(
        (
            timedelta(0),
            -WINDOW,
            -WINDOW - timedelta(seconds=1),
            -WINDOW + timedelta(seconds=1),
            timedelta(seconds=1),
        )
    ),
    st.integers(-200, 2).map(lambda h: timedelta(hours=h)),
    st.integers(-200 * 3600, 3600).map(lambda s: timedelta(seconds=s)),
)
nows = st.datetimes(
    min_value=datetime(2020, 1, 1), max_value=datetime(2035, 1, 1), timezones=st.sampled_from(ZONES)
)


def _build_run(
    rid: UUID | None, status: str, mode: str, phases: list[str], owner: object, changed: datetime
) -> GenerationRun:
    created = changed - timedelta(days=30)
    checkpoint = (
        Checkpoint(run_id=rid, phase="spec", completed_task_ids=phases, created_at=created)
        if phases and rid is not None
        else None
    )
    return GenerationRun(
        id=rid,
        program_name="Docker",
        mode=mode,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        params={} if owner is None else {"owner_id": owner},  # type: ignore[dict-item]
        checkpoint=checkpoint,
        started_at=None if status in ("queued", "cancelled") else created,
        finished_at=changed if status in ("completed", "failed", "cancelled") else None,
        created_at=created,
        updated_at=changed,
    )


@st.composite
def run_sets(draw: st.DrawFn, now: datetime) -> list[GenerationRun]:
    crowded = draw(st.booleans())
    statuses = CROWDED_STATUSES if crowded else ALL_STATUSES
    owners = CROWDED_OWNERS if crowded else ALL_OWNERS
    ids = draw(st.lists(st.uuids(), unique=True, max_size=60))
    runs: list[GenerationRun] = []
    for uid in ids:
        rid = None if draw(st.integers(0, 19)) == 0 else uid
        status = draw(st.sampled_from(statuses))
        mode = draw(st.sampled_from(("review", "review") if crowded else MODES))
        phases = draw(st.lists(st.sampled_from(PHASES), unique=True, max_size=4))
        owner = draw(st.sampled_from(owners))
        changed = (now + draw(change_offsets)).astimezone(draw(st.sampled_from(ZONES)))
        runs.append(_build_run(rid, status, mode, phases, owner, changed))
    return runs


def _oracle(runs: list[GenerationRun], now: datetime) -> list[tuple[str, str, datetime]]:
    rows: list[tuple[str, str, datetime]] = []
    for run in runs:
        if run.id is None or run.params.get("owner_id") != OWNER:
            continue
        done_phases = run.checkpoint.completed_task_ids if run.checkpoint is not None else []
        if run.status in ("completed", "failed"):
            label = run.status
        elif run.status == "paused" and run.mode == "review" and "spec" in done_phases:
            label = "awaiting_approval"
        else:
            continue
        if now - WINDOW <= run.updated_at <= now:
            rows.append((str(run.id), label, run.updated_at))
    rows.sort(key=lambda row: (now - row[2], row[0]))  # newest first, ties by run id
    return rows[:LIMIT]


# Feature: luim-rebrand-and-custom-branding, Property 25: Notifications selection
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(data=st.data(), now=nows)
def test_notifications_selection(data: st.DataObject, now: datetime) -> None:
    runs = data.draw(run_sets(now), label="runs")

    picked = select_notifications(runs, OWNER, now)

    assert [(n.run_id, n.status, n.changed_at) for n in picked] == _oracle(runs, now)
    assert len(picked) <= LIMIT
    assert len({n.run_id for n in picked}) == len(picked)
    for earlier, later in zip(picked, picked[1:]):
        assert earlier.changed_at >= later.changed_at
