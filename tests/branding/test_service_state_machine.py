"""Task 3.3: stateful property tests for the Branding_Service (design Part A).

- Property 3: Reset isolation.
- Property 4: Settings round trip.
- Property 7: Version compare-and-set.
- Property 8: Audit entries for Org_Branding changes.

Each property has its own Hypothesis ``RuleBasedStateMachine``. All four drive the real
:class:`BrandingService` over :class:`InMemoryBrandingStore`, :class:`InMemoryAuditStore` and
:class:`LocalFileStorage` (a fresh directory per example). One injected clock feeds the service,
the branding store and the audit store, and a rule moves it forward. Each machine owns an event
loop and runs every service call to completion on it, so steps run one after another (the
concurrent rules of Property 7 use ``asyncio.gather`` inside one step).

The shared base class keeps a small pure model of the stored Org_Branding (values, locks,
version), every User_Branding_Override (values, version), the Brand_Asset rows (owner and role)
and the number of Audit_Log entries. Every operation predicts its outcome from the model
(saved, 409 conflict, 422 invalid or 503 not recorded), checks the service's answer, checks that
a refused operation changed nothing (settings, versions, asset rows, asset files, audit entries)
and then updates the model. The ``store_matches_model`` invariant compares the store, the asset
files and the Audit_Log with the model after every step.

Colours. Submitted values come from ``tests/branding/strategies.py`` and are valid field by
field. Colour fields (Theme_Tokens and ``inspiration_topics``) are only ever set together as one
"colour bundle" (a palette that passes the Contrast_Check, with topic tints that pass on it) or
cleared together, and they are never locked. Every level therefore holds either a whole passing
palette or no colour at all, so every valid submission passes the Contrast_Check and the
Req 22.10 fallback never replaces a colour. Contrast failures are covered by Properties 5 and 11.
"""

from __future__ import annotations

import asyncio
import copy
import shutil
import tempfile
import uuid
from collections.abc import Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule, run_state_machine_as_test

from ddi_ai.branding import fields as f
from ddi_ai.branding.assets import STORAGE_PREFIX
from ddi_ai.branding.defaults import DefaultBranding, load_default_branding
from ddi_ai.branding.derive import derive_palette
from ddi_ai.branding.fields import FieldKind, is_colour
from ddi_ai.branding.pairs import check_pairs
from ddi_ai.branding.resolve import LOCKED_FIELDS
from ddi_ai.branding.service import (
    ACTION_ORG_ASSET_UPLOADED,
    ACTION_ORG_CHANGED,
    ACTION_ORG_LOCKS_CHANGED,
    ACTION_ORG_RESET,
    ACTION_OVERRIDE_ADMIN_RESET,
    ASSET_URL_PREFIX,
    BrandingInvalid,
    BrandingNotRecorded,
    BrandingService,
    BrandingVersionConflict,
    version_conflict_body,
)
from ddi_ai.branding.store import InMemoryBrandingStore, asset_refs
from ddi_ai.branding.text import normalise
from ddi_ai.branding.validate import LEVEL_ORG, LEVEL_USER, Level
from ddi_ai.security.audit import InMemoryAuditStore
from ddi_ai.storage.files import LocalFileStorage
from tests.branding.strategies import OTHER_USER_ID, PALETTES, USER_ID, invalid_values, topics, values_for
from tests.fixtures.branding.logos import brand_mark, png_bytes, starfield_logo

T0 = datetime(2027, 1, 20, 10, 0, tzinfo=UTC)
ADMIN = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
THIRD_USER_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
USERS: tuple[str, ...] = (USER_ID, OTHER_USER_ID, THIRD_USER_ID)
ORG = "org"  # owner key of Org Brand_Assets in the model (user owners are UUIDs)

SLOW = [HealthCheck.too_slow, HealthCheck.data_too_large, HealthCheck.filter_too_much]
SETTINGS = settings(max_examples=100, stateful_step_count=20, deadline=None, suppress_health_check=SLOW)

# Small images keep each upload's inspection and re-encoding cheap.
LOGO_PNG = png_bytes(starfield_logo(48, 20, stars=8))
MARK_PNG = png_bytes(brand_mark(16))

UNSET: Mapping[str, bool] = {"unset": True}
COLOUR_ORDER: tuple[str, ...] = (*f.THEME_TOKENS, "inspiration_topics")
# Fields submitted with random valid values: no colour field, no Brand_Asset field.
ORG_PLAIN_FIELDS: tuple[str, ...] = tuple(
    n for n in f.VALUE_FIELDS if n not in f.COLOUR_FIELDS and n not in f.ASSET_FIELDS
)
USER_PLAIN_FIELDS: tuple[str, ...] = tuple(n for n in ORG_PLAIN_FIELDS if n in f.USER_OVERRIDABLE)
# Colour fields are never locked (see the module docstring).
LOCKABLE: tuple[str, ...] = tuple(n for n in f.FIELDS if n in f.USER_OVERRIDABLE and n not in f.COLOUR_FIELDS)

SAVED, CONFLICT, INVALID, NOT_RECORDED = "saved", "conflict", "invalid", "not_recorded"

users = st.sampled_from(USERS)
roles = st.sampled_from(f.ASSET_FIELDS)
clock_steps = st.integers(min_value=1, max_value=3 * 86_400)


# --------------------------------------------------------------------------- #
# Value forms
# --------------------------------------------------------------------------- #


def stored_form(name: str, raw: Any) -> Any:
    """The value saving stores for a valid submitted ``raw`` value (NFC text, lower-case colours)."""
    kind = f.FIELDS[name].kind
    if kind is FieldKind.TEXT:
        return normalise(raw)
    if kind is FieldKind.TEXT_LIST:
        return [normalise(item) for item in raw]
    if kind is FieldKind.COLOUR:
        return raw.lower()
    if kind is FieldKind.TOPICS:
        return [{"label": normalise(t["label"]), "glyph": t["glyph"], "tint": t["tint"].lower()} for t in raw]
    if kind is FieldKind.ASSET:
        return {"asset_id": str(uuid.UUID(raw["asset_id"]))}
    return copy.deepcopy(raw)  # BOOL, FONT


def canon(value: Any) -> Any:
    """Comparison form of Property 4: text after NFC, colours ignoring case."""
    if isinstance(value, str):
        return value.lower() if is_colour(value) else normalise(value)
    if isinstance(value, Mapping):
        return {k: canon(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [canon(v) for v in value]
    return value


def _was(values: Mapping[str, Any], name: str) -> Any:
    """A value as an audit entry records it: a copy, or ``{"unset": true}``."""
    return copy.deepcopy(values[name]) if name in values else dict(UNSET)


def expected_org_entry(
    prev_values: Mapping[str, Any], prev_locks: Sequence[str], values: Mapping[str, Any], locks: Sequence[str]
) -> tuple[str, dict[str, Any]]:
    """``(action, details)`` of the audit entry for a saved Org_Branding submission (design table)."""
    changes = [
        {"field": n, "previous": _was(prev_values, n), "new": _was(values, n)}
        for n in f.VALUE_FIELDS
        if _was(prev_values, n) != _was(values, n)
    ]
    if list(prev_locks) != list(locks):
        if not changes:
            return ACTION_ORG_LOCKS_CHANGED, {"previous": list(prev_locks), "new": list(locks)}
        changes.append({"field": LOCKED_FIELDS, "previous": list(prev_locks), "new": list(locks)})
    return ACTION_ORG_CHANGED, {"changes": changes}


def expected_reset_entry(prev_values: Mapping[str, Any], prev_locks: Sequence[str]) -> dict[str, Any]:
    changes = [
        {"field": n, "previous": copy.deepcopy(prev_values[n]), "new": dict(UNSET)}
        for n in f.VALUE_FIELDS
        if n in prev_values
    ]
    if prev_locks:
        changes.append({"field": LOCKED_FIELDS, "previous": list(prev_locks), "new": []})
    return {"changes": changes}


# --------------------------------------------------------------------------- #
# Generators
# --------------------------------------------------------------------------- #


def _cased(colours: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
    return st.builds(lambda c, upper: c.upper() if upper else c, colours, st.booleans())


@st.composite
def colour_bundles(draw: st.DrawFn) -> dict[str, Any]:
    """Every colour field at once: a passing palette with passing topic tints, or all cleared."""
    if draw(st.integers(min_value=0, max_value=3)) == 0:
        return dict.fromkeys(COLOUR_ORDER)  # None clears each field
    palette = draw(st.sampled_from(PALETTES))
    out: dict[str, Any] = {name: draw(_cased(st.just(palette.tokens[name]))) for name in f.THEME_TOKENS}
    chosen: list[dict[str, str]] = []
    if palette.tints:
        chosen = draw(st.lists(topics(_cased(st.sampled_from(palette.tints)), raw=True), max_size=3))
        if check_pairs(derive_palette(dict(palette.tokens), [t["tint"].lower() for t in chosen])):
            chosen = []  # the empty list always passes with a palette of PALETTES
    out["inspiration_topics"] = chosen
    return out


@st.composite
def plain_entries(draw: st.DrawFn, names: tuple[str, ...], level: Level) -> dict[str, Any]:
    """A partial submission of valid raw values (one in four entries clears its field)."""
    if not names:
        return {}
    chosen = draw(st.lists(st.sampled_from(names), unique=True, max_size=4))
    out: dict[str, Any] = {}
    for name in chosen:
        clear = draw(st.integers(min_value=0, max_value=3)) == 0
        out[name] = None if clear else draw(values_for(name, level, raw=True))
    return out


lock_lists = st.one_of(st.none(), st.lists(st.sampled_from(LOCKABLE), unique=True, max_size=5))


# --------------------------------------------------------------------------- #
# Model and base machine
# --------------------------------------------------------------------------- #


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@dataclass
class Stored:
    values: dict[str, Any] = field(default_factory=dict)
    version: int = 0


@dataclass(frozen=True)
class Change:
    """A saved operation: the model values and locks before it, and the service's answer."""

    prev_values: dict[str, Any]
    prev_locks: list[str]
    result: Any
    asset_id: str | None = None


class BrandingMachine(RuleBasedStateMachine):
    """Model, operations and the store invariant shared by the four machines (no rules here)."""

    def __init__(self, default: DefaultBranding, root: Path) -> None:
        super().__init__()
        self.loop = asyncio.new_event_loop()
        self.clock = Clock(T0)
        self.audit = InMemoryAuditStore(clock=self.clock)
        self.store = InMemoryBrandingStore(audit=self.audit.append, clock=self.clock)
        self.dir = Path(tempfile.mkdtemp(prefix="branding-sm-", dir=root))
        self.storage = LocalFileStorage(self.dir)
        self.service = BrandingService(self.store, default, storage=self.storage, clock=self.clock)
        self.default_values = default.values()
        # Model.
        self.org = Stored()
        self.org_locks: list[str] = []
        self.overrides: dict[str, Stored] = {u: Stored() for u in USERS}
        self.assets: dict[str, tuple[str, str]] = {}  # asset id -> (owner, role)
        self.audit_count = 0

    def teardown(self) -> None:
        try:
            self.loop.run_until_complete(self.loop.shutdown_default_executor())
        finally:
            self.loop.close()
            shutil.rmtree(self.dir, ignore_errors=True)

    def run(self, coro: Coroutine[Any, Any, Any]) -> Any:
        return self.loop.run_until_complete(coro)

    # ------------------------------------------------------------ reading the real state

    def snapshot(self) -> tuple[Any, ...]:
        """Everything a refused operation must leave unchanged."""
        org = self.run(self.store.org())
        overrides = {u: self.run(self.store.override(u)) for u in USERS}
        return (
            copy.deepcopy(dict(org.values)),
            tuple(org.locked_fields),
            org.version,
            {u: (copy.deepcopy(dict(o.values)), o.version) for u, o in overrides.items()},
            {row.id: row for row in self.run(self.store.asset_rows())},
            len(list(self.audit.records)),
            tuple(self.storage.list(STORAGE_PREFIX.rstrip("/"))),
        )

    def stored_state(self) -> tuple[Any, ...]:
        """The stored Org_Branding and every override (values, locks, versions)."""
        org = self.run(self.store.org())
        return (
            (copy.deepcopy(dict(org.values)), tuple(org.locked_fields), org.version),
            {u: (copy.deepcopy(dict(o.values)), o.version) for u in USERS for o in [self.run(self.store.override(u))]},
        )

    # ------------------------------------------------------------ generators that need the model

    def assets_of(self, owner: str, role: str) -> list[str]:
        """Asset ids of ``owner`` and ``role``, in upload order."""
        return [aid for aid, (o, r) in self.assets.items() if o == owner and r == role]

    def asset_entries(self, data: st.DataObject, owner: str, allowed: Sequence[str]) -> dict[str, Any]:
        """For some roles: a clear, or a reference to one of ``owner``'s uploads (any id case)."""
        out: dict[str, Any] = {}
        for role in allowed:
            ids = self.assets_of(owner, role)
            choice = data.draw(st.sampled_from(("skip", "clear", "ref") if ids else ("skip", "clear")), label=role)
            if choice == "clear":
                out[role] = None
            elif choice == "ref":
                aid = data.draw(st.sampled_from(ids), label=f"{role} asset")
                out[role] = {"asset_id": aid.upper() if data.draw(st.booleans(), label="upper id") else aid}
        return out

    def org_submission(self, data: st.DataObject) -> dict[str, Any]:
        sub = data.draw(plain_entries(ORG_PLAIN_FIELDS, LEVEL_ORG), label="org values")
        if data.draw(st.booleans(), label="org colours"):
            sub.update(data.draw(colour_bundles(), label="org bundle"))
        sub.update(self.asset_entries(data, ORG, f.ASSET_FIELDS))
        if data.draw(st.booleans(), label="org locks"):
            sub[LOCKED_FIELDS] = data.draw(lock_lists, label="locks")
        return sub

    def user_submission(self, data: st.DataObject, user: str | None = None) -> tuple[dict[str, Any], str]:
        """``(submission, user)`` with no locked field; ``user`` is drawn when not given."""
        if user is None:
            user = data.draw(users, label="user")
        allowed = tuple(n for n in USER_PLAIN_FIELDS if n not in self.org_locks)
        sub = data.draw(plain_entries(allowed, LEVEL_USER), label="user values")
        if data.draw(st.booleans(), label="user colours"):
            sub.update(data.draw(colour_bundles(), label="user bundle"))
        sub.update(self.asset_entries(data, user, [r for r in f.ASSET_FIELDS if r not in self.org_locks]))
        return sub, user

    @staticmethod
    def inject_invalid(data: st.DataObject, sub: dict[str, Any], level: Level) -> None:
        """Add one entry that validation must refuse (unknown name or a broken value)."""
        if data.draw(st.booleans(), label="unknown name"):
            sub["website"] = data.draw(st.text(max_size=5), label="unknown value")
            return
        names = ORG_PLAIN_FIELDS if level == LEVEL_ORG else USER_PLAIN_FIELDS
        name = data.draw(st.sampled_from(names), label="invalid field")
        sub[name] = data.draw(invalid_values(name, level), label="invalid value")[0]

    @staticmethod
    def draw_version(data: st.DataObject, current: int) -> int:
        """The current version, or any version up to two ahead (which may be the current one)."""
        return data.draw(st.one_of(st.just(current), st.integers(min_value=0, max_value=current + 2)), label="version")

    # ------------------------------------------------------------ model updates

    def apply_org(self, sub: Mapping[str, Any]) -> None:
        for name, raw in sub.items():
            if name == LOCKED_FIELDS:
                self.org_locks = list(raw) if raw is not None else []
            elif raw is None:
                self.org.values.pop(name, None)
            else:
                self.org.values[name] = stored_form(name, raw)

    def apply_override(self, user: str, sub: Mapping[str, Any]) -> None:
        values = self.overrides[user].values
        for name, raw in sub.items():
            if raw is None:
                values.pop(name, None)
            else:
                values[name] = stored_form(name, raw)

    # ------------------------------------------------------------ operations

    def call(self, coro: Coroutine[Any, Any, Any]) -> tuple[str, Any]:
        try:
            return SAVED, self.run(coro)
        except BrandingVersionConflict as exc:
            return CONFLICT, exc
        except BrandingInvalid as exc:
            return INVALID, exc
        except BrandingNotRecorded as exc:
            return NOT_RECORDED, exc

    def settle(self, expected: str, outcome: str, result: Any, current: int, before: tuple[Any, ...]) -> None:
        """Check the outcome; a refused operation answers as designed and changes nothing."""
        assert outcome == expected, f"expected {expected}, got {outcome}: {result!r}"
        if outcome == CONFLICT:
            assert result.current_version == current
            assert version_conflict_body(result)["current_version"] == current
        if outcome == INVALID:
            assert result.status == 422 and result.fields
        if outcome == NOT_RECORDED:
            assert result.status == 503 and result.code == "not_recorded"
        if outcome != SAVED:
            assert self.snapshot() == before

    def op_save_org(self, version: int, sub: dict[str, Any], *, invalid: bool = False) -> Change | None:
        current = self.org.version
        if version != current:
            expected = CONFLICT
        elif invalid:
            expected = INVALID
        elif self.audit.unavailable:
            expected = NOT_RECORDED
        else:
            expected = SAVED
        before = self.snapshot()
        outcome, result = self.call(self.service.save_org(ADMIN, version, copy.deepcopy(sub)))
        self.settle(expected, outcome, result, current, before)
        if outcome != SAVED:
            return None
        change = Change(copy.deepcopy(self.org.values), list(self.org_locks), result)
        self.apply_org(sub)
        self.org.version += 1
        assert result["version"] == self.org.version
        self.audit_count += 1
        return change

    def op_reset_org(self, version: int) -> Change | None:
        current = self.org.version
        expected = CONFLICT if version != current else NOT_RECORDED if self.audit.unavailable else SAVED
        before = self.snapshot()
        outcome, result = self.call(self.service.reset_org(ADMIN, version))
        self.settle(expected, outcome, result, current, before)
        if outcome != SAVED:
            return None
        change = Change(copy.deepcopy(self.org.values), list(self.org_locks), result)
        self.org.values, self.org_locks = {}, []
        self.org.version += 1
        assert result["version"] == self.org.version
        self.audit_count += 1
        return change

    def op_save_override(self, user: str, version: int, sub: dict[str, Any], *, invalid: bool = False) -> Change | None:
        target = self.overrides[user]
        current = target.version
        expected = CONFLICT if version != current else INVALID if invalid else SAVED
        before = self.snapshot()
        outcome, result = self.call(self.service.save_override(user, version, copy.deepcopy(sub)))
        self.settle(expected, outcome, result, current, before)
        if outcome != SAVED:
            return None
        change = Change(copy.deepcopy(target.values), list(self.org_locks), result)
        self.apply_override(user, sub)
        target.version += 1
        assert result["version"] == target.version
        return change

    def op_reset_override(self, user: str, version: int) -> Change | None:
        target = self.overrides[user]
        current = target.version
        expected = CONFLICT if version != current else SAVED
        before = self.snapshot()
        outcome, result = self.call(self.service.reset_override(user, version))
        self.settle(expected, outcome, result, current, before)
        if outcome != SAVED:
            return None
        change = Change(copy.deepcopy(target.values), list(self.org_locks), result)
        target.values = {}
        target.version += 1
        assert result["version"] == target.version
        assert result["effective"]["override"] == {}
        return change

    def op_admin_reset_override(self, user: str) -> Change | None:
        target = self.overrides[user]
        expected = NOT_RECORDED if self.audit.unavailable else SAVED
        before = self.snapshot()
        outcome, result = self.call(self.service.admin_reset_override(ADMIN, user))
        self.settle(expected, outcome, result, target.version, before)
        if outcome != SAVED:
            return None
        change = Change(copy.deepcopy(target.values), list(self.org_locks), result)
        if target.version > 0:  # a stored row is emptied with version + 1; no row stays no row
            target.values = {}
            target.version += 1
        self.audit_count += 1
        return change

    def op_upload(self, level: Level, role: str, version: int, user: str | None = None) -> Change | None:
        target = self.org if level == LEVEL_ORG else self.overrides[user or ""]
        current = target.version
        if version != current:
            expected = CONFLICT
        elif level == LEVEL_USER and role in self.org_locks:
            expected = INVALID
        elif level == LEVEL_ORG and self.audit.unavailable:
            expected = NOT_RECORDED
        else:
            expected = SAVED
        data = LOGO_PNG if role == "logo" else MARK_PNG
        actor = ADMIN if level == LEVEL_ORG else user
        before = self.snapshot()
        outcome, result = self.call(self.service.upload_asset(level, role, data, version=version, actor_id=actor))
        self.settle(expected, outcome, result, current, before)
        if outcome != SAVED:
            return None
        asset_id = result["asset_id"]
        assert asset_id not in self.assets
        change = Change(copy.deepcopy(target.values), list(self.org_locks), result, asset_id)
        self.assets[asset_id] = (ORG if level == LEVEL_ORG else str(user), role)
        target.values[role] = {"asset_id": asset_id}
        target.version += 1
        assert result["version"] == target.version
        if level == LEVEL_ORG:
            self.audit_count += 1
        return change

    # ------------------------------------------------------------ checks

    def check_effective(self, user: str) -> dict[str, Any]:
        """Per-field resolution: an unlocked override field, else the Org field, else the Default."""
        body = self.run(self.service.effective(user))
        stored = self.overrides[user]
        assert body["version"] == stored.version
        assert canon(body["override"]) == canon(stored.values)
        assert body["locked_fields"] == self.org_locks
        assert body["replaced_colour_fields"] == []
        for name in f.VALUE_FIELDS:
            got = body["fields"][name]
            if name in f.USER_OVERRIDABLE and name not in self.org_locks and name in stored.values:
                source, want = "user", stored.values[name]
            elif name in self.org.values:
                source, want = "org", self.org.values[name]
            else:
                source, want = "default", self.default_values[name]
            assert got["source"] == source, (user, name, got)
            if name in f.ASSET_FIELDS:
                if source == "default":
                    assert got["value"]["kind"] == "default"
                else:
                    assert got["value"]["asset_id"] == want["asset_id"]
                    assert got["value"]["url"] == ASSET_URL_PREFIX + want["asset_id"]
            else:
                assert canon(got["value"]) == canon(want), (user, name)
        return body

    @invariant()
    def store_matches_model(self) -> None:
        org = self.run(self.store.org())
        assert org.version == self.org.version
        assert canon(dict(org.values)) == canon(self.org.values)
        assert list(org.locked_fields) == self.org_locks
        for user, model in self.overrides.items():
            stored = self.run(self.store.override(user))
            assert stored.version == model.version
            assert canon(dict(stored.values)) == canon(model.values)
        rows = {row.id: row for row in self.run(self.store.asset_rows())}
        assert set(rows) == set(self.assets)
        for asset_id, (owner, role) in self.assets.items():
            row = rows[asset_id]
            assert row.role == role
            if owner == ORG:
                assert (row.owner_kind, row.owner_user_id) == ("org", None)
            else:
                assert (row.owner_kind, row.owner_user_id) == ("user", owner)
        # No GC runs here: a committed upload keeps its file, a refused one leaves none.
        assert set(self.storage.list(STORAGE_PREFIX.rstrip("/"))) == {row.storage_key for row in rows.values()}
        assert len(list(self.audit.records)) == self.audit_count


# --------------------------------------------------------------------------- #
# Property 3: Reset isolation
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 3: Reset isolation
class ResetIsolationMachine(BrandingMachine):
    """**Validates: Requirements 21.3, 21.5, 21.6**

    Saves and uploads build up Org_Branding and several overrides; resets of one override
    (by the user or an Admin) and of the Org_Branding must touch nothing else.
    """

    @rule(data=st.data())
    def save_org(self, data: st.DataObject) -> None:
        assert self.op_save_org(self.org.version, self.org_submission(data)) is not None

    @rule(data=st.data())
    def save_override(self, data: st.DataObject) -> None:
        sub, user = self.user_submission(data)
        assert self.op_save_override(user, self.overrides[user].version, sub) is not None

    @rule(role=roles)
    def upload_org(self, role: str) -> None:
        self.op_upload(LEVEL_ORG, role, self.org.version)

    @rule(user=users, role=roles)
    def upload_user(self, user: str, role: str) -> None:
        self.op_upload(LEVEL_USER, role, self.overrides[user].version, user)

    def _check_override_reset(self, user: str, before: tuple[Any, ...]) -> None:
        (org_before, users_before) = before
        org_after, users_after = self.stored_state()
        assert org_after == org_before  # Org_Branding untouched
        for other in USERS:
            if other != user:
                assert users_after[other] == users_before[other]  # other overrides untouched
        values, _version = users_after[user]
        assert values == {} and asset_refs(values) == {}  # asset references included

    @rule(user=users)
    def reset_override(self, user: str) -> None:
        before = self.stored_state()
        assert self.op_reset_override(user, self.overrides[user].version) is not None
        self._check_override_reset(user, before)

    @rule(user=users)
    def admin_reset_override(self, user: str) -> None:
        before = self.stored_state()
        assert self.op_admin_reset_override(user) is not None
        self._check_override_reset(user, before)

    @rule()
    def reset_org(self) -> None:
        _, users_before = self.stored_state()
        assert self.op_reset_org(self.org.version) is not None
        (values, locks, _version), users_after = self.stored_state()
        assert values == {} and locks == ()
        assert users_after == users_before  # every override untouched

    def _stored_unlocked(self) -> list[tuple[str, str]]:
        return [
            (u, n)
            for u in USERS
            for n in LOCKABLE
            if n in self.overrides[u].values and n not in self.org_locks
        ]

    @precondition(lambda self: self._stored_unlocked())
    @rule(data=st.data())
    def lock_then_unlock(self, data: st.DataObject) -> None:
        user, name = data.draw(st.sampled_from(self._stored_unlocked()), label="stored field")
        stored = copy.deepcopy(self.overrides[user].values[name])
        locks = [*self.org_locks, name]

        assert self.op_save_org(self.org.version, {LOCKED_FIELDS: locks}) is not None
        locked = self.check_effective(user)
        assert locked["fields"][name]["source"] != "user"
        assert canon(self.run(self.store.override(user)).values[name]) == canon(stored)  # kept while locked

        assert self.op_save_org(self.org.version, {LOCKED_FIELDS: [n for n in locks if n != name]}) is not None
        unlocked = self.check_effective(user)
        assert unlocked["fields"][name]["source"] == "user"
        if name not in f.ASSET_FIELDS:
            assert canon(unlocked["fields"][name]["value"]) == canon(stored)
        else:
            assert unlocked["fields"][name]["value"]["asset_id"] == stored["asset_id"]

    @rule(seconds=clock_steps)
    def advance_clock(self, seconds: int) -> None:
        self.clock.now += timedelta(seconds=seconds)

    @invariant()
    def every_user_resolves_from_the_stored_state(self) -> None:
        for user in USERS:
            self.check_effective(user)


# --------------------------------------------------------------------------- #
# Property 4: Settings round trip
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 4: Settings round trip
class RoundTripMachine(BrandingMachine):
    """**Validates: Requirements 21.9**

    Every saved submission reads back (from the store and through the service) as the same set
    of fields: text equal after NFC, colours equal ignoring case, list items in order and the
    same Brand_Asset references.
    """

    def _check_org_read_back(self, result: Mapping[str, Any]) -> None:
        settings_body = self.run(self.service.org_settings())
        assert canon(result["org"]) == canon(settings_body)
        assert settings_body["version"] == self.org.version
        assert settings_body["locked_fields"] == self.org_locks
        assert settings_body["replaced_colour_fields"] == []
        for name in f.VALUE_FIELDS:
            got = settings_body["fields"][name]
            if name not in self.org.values:
                assert got == UNSET, name
            elif name in f.ASSET_FIELDS:
                assert got["value"]["kind"] == "asset"
                assert got["value"]["asset_id"] == self.org.values[name]["asset_id"]
            else:
                assert canon(got["value"]) == canon(self.org.values[name]), name
        org = self.run(self.store.org())
        assert set(org.values) == set(self.org.values)
        assert (org.updated_at, org.updated_by) == (self.clock.now, ADMIN)

    def _check_override_read_back(self, user: str, result: Mapping[str, Any]) -> None:
        body = self.run(self.service.effective(user))
        assert canon(result["effective"]) == canon(body)
        assert set(body["override"]) == set(self.overrides[user].values)
        assert canon(body["override"]) == canon(self.overrides[user].values)
        stored = self.run(self.store.override(user))
        assert stored.updated_at == self.clock.now

    @rule(data=st.data())
    def save_org(self, data: st.DataObject) -> None:
        change = self.op_save_org(self.org.version, self.org_submission(data))
        assert change is not None
        self._check_org_read_back(change.result)

    @rule(data=st.data())
    def save_override(self, data: st.DataObject) -> None:
        sub, user = self.user_submission(data)
        change = self.op_save_override(user, self.overrides[user].version, sub)
        assert change is not None
        self._check_override_read_back(user, change.result)

    def _check_new_asset(self, change: Change, owner: str, role: str) -> None:
        assert change.asset_id is not None
        row = self.run(self.store.asset(change.asset_id))
        assert row is not None and row.role == role and row.created_at == self.clock.now
        assert self.storage.exists(row.storage_key)
        assert self.assets[change.asset_id] == (owner, role)

    @rule(role=roles)
    def upload_org(self, role: str) -> None:
        change = self.op_upload(LEVEL_ORG, role, self.org.version)
        assert change is not None
        self._check_new_asset(change, ORG, role)
        self._check_org_read_back(change.result)

    @rule(user=users, role=roles)
    def upload_user(self, user: str, role: str) -> None:
        change = self.op_upload(LEVEL_USER, role, self.overrides[user].version, user)
        if change is not None:  # None: the role is locked (checked by op_upload)
            self._check_new_asset(change, user, role)
            self._check_override_read_back(user, change.result)

    @rule(seconds=clock_steps)
    def advance_clock(self, seconds: int) -> None:
        self.clock.now += timedelta(seconds=seconds)


# --------------------------------------------------------------------------- #
# Property 7: Version compare-and-set
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 7: Version compare-and-set
class VersionMachine(BrandingMachine):
    """**Validates: Requirements 22.12, 23.8, 24.7**

    Writes, resets and uploads carry the current version or another one. An operation is saved
    if and only if its version is the stored one; a save adds exactly 1; a refusal is a 409 with
    the current version and changes nothing (``op_*``/``settle``). Concurrent operations with the
    same version save exactly one. An override or the Org_Branding references at most one Logo,
    one Brand_Mark and one Hero_Art.
    """

    @rule(data=st.data())
    def save_org(self, data: st.DataObject) -> None:
        sub = self.org_submission(data)
        invalid = data.draw(st.integers(min_value=0, max_value=5), label="invalid?") == 0
        if invalid:
            self.inject_invalid(data, sub, LEVEL_ORG)
        self.op_save_org(self.draw_version(data, self.org.version), sub, invalid=invalid)

    @rule(data=st.data())
    def reset_org(self, data: st.DataObject) -> None:
        self.op_reset_org(self.draw_version(data, self.org.version))

    @rule(data=st.data())
    def save_override(self, data: st.DataObject) -> None:
        sub, user = self.user_submission(data)
        invalid = data.draw(st.integers(min_value=0, max_value=5), label="invalid?") == 0
        if invalid:
            self.inject_invalid(data, sub, LEVEL_USER)
        self.op_save_override(user, self.draw_version(data, self.overrides[user].version), sub, invalid=invalid)

    @rule(user=users, data=st.data())
    def reset_override(self, user: str, data: st.DataObject) -> None:
        self.op_reset_override(user, self.draw_version(data, self.overrides[user].version))

    @rule(user=users)
    def admin_reset_override(self, user: str) -> None:
        self.op_admin_reset_override(user)

    @rule(role=roles, data=st.data())
    def upload_org(self, role: str, data: st.DataObject) -> None:
        self.op_upload(LEVEL_ORG, role, self.draw_version(data, self.org.version))

    @rule(user=users, role=roles, data=st.data())
    def upload_user(self, user: str, role: str, data: st.DataObject) -> None:
        self.op_upload(LEVEL_USER, role, self.draw_version(data, self.overrides[user].version), user)

    def _gather(self, coros: Sequence[Coroutine[Any, Any, Any]]) -> list[Any]:
        async def both() -> list[Any]:
            return list(await asyncio.gather(*coros, return_exceptions=True))

        return self.run(both())

    def _one_winner(self, results: list[Any], version: int) -> int:
        """Index of the single saved result; the other is a 409 naming the new version."""
        won = [i for i, r in enumerate(results) if isinstance(r, dict)]
        assert len(won) == 1, results
        loser = results[1 - won[0]]
        assert isinstance(loser, BrandingVersionConflict), loser
        assert loser.current_version == version + 1
        assert results[won[0]]["version"] == version + 1
        return won[0]

    @rule(data=st.data())
    def concurrent_org_saves(self, data: st.DataObject) -> None:
        version = self.org.version
        subs = [self.org_submission(data) for _ in range(2)]
        results = self._gather([self.service.save_org(ADMIN, version, copy.deepcopy(s)) for s in subs])
        winner = self._one_winner(results, version)
        self.apply_org(subs[winner])
        self.org.version += 1
        self.audit_count += 1  # only the saved one is recorded

    @rule(data=st.data())
    def concurrent_override_saves(self, data: st.DataObject) -> None:
        sub, user = self.user_submission(data)
        subs = [sub, self.user_submission(data, user)[0]]
        version = self.overrides[user].version
        results = self._gather([self.service.save_override(user, version, copy.deepcopy(s)) for s in subs])
        winner = self._one_winner(results, version)
        self.apply_override(user, subs[winner])
        self.overrides[user].version += 1

    @rule(role=roles, user=st.one_of(st.none(), users))
    def concurrent_uploads(self, role: str, user: str | None) -> None:
        if user is not None and role in self.org_locks:
            return  # both would be refused before storing; op_upload covers that case
        level: Level = LEVEL_ORG if user is None else LEVEL_USER
        target = self.org if user is None else self.overrides[user]
        actor = ADMIN if user is None else user
        data = LOGO_PNG if role == "logo" else MARK_PNG
        version = target.version
        results = self._gather(
            [self.service.upload_asset(level, role, data, version=version, actor_id=actor) for _ in range(2)]
        )
        winner = results[self._one_winner(results, version)]
        asset_id = winner["asset_id"]
        self.assets[asset_id] = (ORG if user is None else user, role)
        target.values[role] = {"asset_id": asset_id}
        target.version += 1
        if user is None:
            self.audit_count += 1
        # The losing upload's file is gone (store_matches_model compares files and rows).

    @invariant()
    def at_most_one_asset_per_role(self) -> None:
        rows = {row.id: row for row in self.run(self.store.asset_rows())}
        stored = [(ORG, self.run(self.store.org()).values)]
        stored += [(u, self.run(self.store.override(u)).values) for u in USERS]
        for owner, values in stored:
            refs = asset_refs(values)
            per_role: dict[str, int] = {}
            for name, asset_id in refs.items():
                assert set(values[name]) == {"asset_id"}  # one reference per field
                row = rows[asset_id]
                assert row.role == name
                assert (row.owner_kind == "org") == (owner == ORG)
                per_role[row.role] = per_role.get(row.role, 0) + 1
            assert all(count == 1 for count in per_role.values())
            assert all(name in f.ASSET_FIELDS for name in refs)


# --------------------------------------------------------------------------- #
# Property 8: Audit entries for Org_Branding changes
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 8: Audit entries for Org_Branding changes
class AuditMachine(BrandingMachine):
    """**Validates: Requirements 24.5, 24.11**

    Org_Branding changes, resets, Org asset uploads and lock changes, at current or stale
    versions, valid or not, with the Audit_Log up or down. A saved change adds exactly one entry
    (the Admin, the action, every changed field with previous and new values, assets by id,
    unset as unset); a refused one adds none; when the audit append fails nothing is saved and
    no asset row or file is kept (``settle`` compares the whole snapshot).
    """

    def _check_entry(self, action: str, details: Mapping[str, Any], target_id: str | None = None) -> None:
        records = list(self.audit.records)
        assert len(records) == self.audit_count
        entry = records[-1]
        assert (entry.action, entry.actor_id, entry.target_id, entry.outcome) == (action, ADMIN, target_id, "success")
        assert entry.ts == self.clock.now
        assert canon(entry.details) == canon(details), (entry.details, details)

    @rule(data=st.data())
    def save_org(self, data: st.DataObject) -> None:
        sub = self.org_submission(data)
        invalid = data.draw(st.integers(min_value=0, max_value=4), label="invalid?") == 0
        if invalid:
            self.inject_invalid(data, sub, LEVEL_ORG)
        change = self.op_save_org(self.draw_version(data, self.org.version), sub, invalid=invalid)
        if change is not None:
            action, details = expected_org_entry(change.prev_values, change.prev_locks, self.org.values, self.org_locks)
            self._check_entry(action, details)

    @rule(data=st.data())
    def change_locks_only(self, data: st.DataObject) -> None:
        locks = data.draw(lock_lists, label="locks")
        change = self.op_save_org(self.draw_version(data, self.org.version), {LOCKED_FIELDS: locks})
        if change is not None:
            action, details = expected_org_entry(change.prev_values, change.prev_locks, self.org.values, self.org_locks)
            self._check_entry(action, details)

    @rule(data=st.data())
    def reset_org(self, data: st.DataObject) -> None:
        change = self.op_reset_org(self.draw_version(data, self.org.version))
        if change is not None:
            self._check_entry(ACTION_ORG_RESET, expected_reset_entry(change.prev_values, change.prev_locks))

    @rule(role=roles, data=st.data())
    def upload_org(self, role: str, data: st.DataObject) -> None:
        change = self.op_upload(LEVEL_ORG, role, self.draw_version(data, self.org.version))
        if change is not None:
            details = {"field": role, "previous": _was(change.prev_values, role), "new": {"asset_id": change.asset_id}}
            self._check_entry(ACTION_ORG_ASSET_UPLOADED, details)

    @rule(user=users)
    def admin_reset_override(self, user: str) -> None:
        if self.op_admin_reset_override(user) is not None:
            self._check_entry(ACTION_OVERRIDE_ADMIN_RESET, {}, target_id=user)

    @rule(down=st.booleans())
    def set_audit_down(self, down: bool) -> None:
        self.audit.unavailable = down

    @rule(seconds=clock_steps)
    def advance_clock(self, seconds: int) -> None:
        self.clock.now += timedelta(seconds=seconds)


# --------------------------------------------------------------------------- #
# Test entry points
# --------------------------------------------------------------------------- #


@pytest.fixture
def default(default_branding_tree: Any) -> DefaultBranding:
    return load_default_branding(default_branding_tree.default_file, default_branding_tree.asset_root)


# Feature: luim-rebrand-and-custom-branding, Property 3: Reset isolation
def test_property_3_reset_isolation(default: DefaultBranding, tmp_path: Path) -> None:
    """**Validates: Requirements 21.3, 21.5, 21.6**"""
    run_state_machine_as_test(lambda: ResetIsolationMachine(default, tmp_path), settings=SETTINGS)


# Feature: luim-rebrand-and-custom-branding, Property 4: Settings round trip
def test_property_4_settings_round_trip(default: DefaultBranding, tmp_path: Path) -> None:
    """**Validates: Requirements 21.9**"""
    run_state_machine_as_test(lambda: RoundTripMachine(default, tmp_path), settings=SETTINGS)


# Feature: luim-rebrand-and-custom-branding, Property 7: Version compare-and-set
def test_property_7_version_compare_and_set(default: DefaultBranding, tmp_path: Path) -> None:
    """**Validates: Requirements 22.12, 23.8, 24.7**"""
    run_state_machine_as_test(lambda: VersionMachine(default, tmp_path), settings=SETTINGS)


# Feature: luim-rebrand-and-custom-branding, Property 8: Audit entries for Org_Branding changes
def test_property_8_audit_entries_for_org_changes(default: DefaultBranding, tmp_path: Path) -> None:
    """**Validates: Requirements 24.5, 24.11**"""
    run_state_machine_as_test(lambda: AuditMachine(default, tmp_path), settings=SETTINGS)
