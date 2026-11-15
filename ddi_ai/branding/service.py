"""Branding_Service (design Part A; Req 3.9, 21-25).

:class:`BrandingService` reads and writes Org_Branding and User_Branding_Overrides through a
:class:`~ddi_ai.branding.store.BrandingStore`, validates submissions with
:func:`~ddi_ai.branding.validate.validate_submission`, resolves branding with the pure
functions of :mod:`ddi_ai.branding.resolve`, and stores uploads with
:func:`~ddi_ai.branding.assets.store_asset`.

Reads
    :meth:`~BrandingService.public` (the 16 fields of Req 24.1, Org else Default),
    :meth:`~BrandingService.effective` (a user's Effective_Branding with sources, Req 24.2),
    :meth:`~BrandingService.org_settings` (the stored Org_Branding, unset fields marked,
    Req 24.3) and :meth:`~BrandingService.org_names` (Org-resolved names for MFA, mail and
    consent).

Writes
    Every write names the version it is based on. The service checks it against the stored
    version first (a stale version is a :class:`~ddi_ai.branding.store.BrandingVersionConflict`
    without validation work), validates, and then saves through the store's compare-and-set,
    which settles concurrent writes (Req 22.12, 24.7). Org changes carry their Audit_Log entry
    into the same transaction; when it cannot be written nothing is saved, Admins are alerted
    and :class:`BrandingNotRecorded` (503 ``not_recorded``) is raised (Req 24.11).

Audit entries (Req 24.5, 24.6), ``actor_id`` = the Admin, ``outcome`` = ``success``:

- ``branding.org.changed``: ``{"changes": [{"field", "previous", "new"}]}``; Brand_Assets as
  ``{"asset_id": "<uuid>"}``, unset as ``{"unset": true}``. A lock change in the same save is
  the change of field ``locked_fields`` (lists of field names).
- ``branding.org.reset``: the same shape, every previously set field to unset.
- ``branding.org.asset_uploaded``: ``{"field", "previous", "new"}``.
- ``branding.org.locks_changed``: ``{"previous": [...], "new": [...]}`` when only locks change.
- ``branding.override.admin_reset``: ``target_id`` = the user, ``details`` = ``{}``.

A value that the Audit_Log's ``_no_email`` guard would refuse (it contains an email address)
is recorded as ``{"redacted": true}``.

Brand_Asset values in responses (design "Effective branding response"):
``{"kind": "default", "field": <name>}`` for a Default_Branding image and
``{"kind": "asset", "asset_id": <uuid>, "url": "/api/branding/assets/<uuid>"}`` for an
uploaded one. A Logo value always carries ``rep_color`` and ``opaque``.

Replaced Default_Branding (design "Error Handling", startup): when the stored Org colours fail
the Contrast_Check against the current Default_Branding, resolution takes those colour fields
from the Default_Branding (``resolve_org``). :meth:`~BrandingService.check_default_compatibility`
logs an error and raises an ``admin_alerts`` row naming the fields; :meth:`org_settings` lists
them in ``replaced_colour_fields`` for the Org Branding_Editor.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from ddi_ai.branding import assets
from ddi_ai.branding.assets import (
    ROLE_LOGO,
    ROLES,
    AssetRejected,
    AssetStorageError,
    BrandAssetRecord,
    parse_asset_id,
)
from ddi_ai.branding.defaults import DefaultBranding, load_configured_default_branding, load_icon_glyphs, resolve_repo_path
from ddi_ai.branding.fields import ASSET_FIELDS, VALUE_FIELDS
from ddi_ai.branding.resolve import LOCKED_FIELDS, public_view, resolve_effective, resolve_org
from ddi_ai.branding.store import (
    BrandAssetUnavailable,
    BrandingStore,
    BrandingVersionConflict,
    OrgBrandingRecord,
    asset_record,
    asset_refs,
)
from ddi_ai.branding.validate import (
    ASSET_REF_KEY,
    LEVEL_ORG,
    LEVEL_USER,
    RULE_ASSET_UNAVAILABLE,
    RULE_LOCKED_FIELD,
    AssetInfo,
    FieldProblem,
    Level,
    ValidationContext,
    ValidationResult,
    validate_submission,
)
from ddi_ai.security.audit import AuditEntry, AuditEntryError, AuditError, _no_email
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

ASSET_URL_PREFIX = "/api/branding/assets/"
DEFAULT_VERSION_PREFIX = "sha256:"

ACTION_ORG_CHANGED = "branding.org.changed"
ACTION_ORG_RESET = "branding.org.reset"
ACTION_ORG_ASSET_UPLOADED = "branding.org.asset_uploaded"
ACTION_ORG_LOCKS_CHANGED = "branding.org.locks_changed"
ACTION_OVERRIDE_ADMIN_RESET = "branding.override.admin_reset"

# admin_alerts.kind when stored Org colours fail against a replaced Default_Branding.
ALERT_ORG_CONTRAST_REPLACED = "branding_org_contrast_replaced"

UNSET_VALUE: Mapping[str, bool] = {"unset": True}
REDACTED_VALUE: Mapping[str, bool] = {"redacted": True}

NOT_RECORDED_MESSAGE = "The change was not saved because it could not be recorded. Try again."
VERSION_CONFLICT_MESSAGE = "The branding was changed elsewhere. Reload it and try again."
_ASSET_UNAVAILABLE_MESSAGE = "The Brand_Asset is not available."
_LOCKED_MESSAGE = "This field is locked by the organisation."

_MISSING = object()


def _utc_now() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


class BrandingServiceError(Exception):
    """A refused branding request. ``status`` and :meth:`body` give the HTTP answer."""

    status: int = 500
    code: str = "branding_error"

    def body(self) -> dict[str, Any]:
        return {"error": self.code, "message": str(self)}


class BrandingInvalid(BrandingServiceError):
    """422 ``invalid_input`` with ``fields`` and ``pairs`` (design Part A step 5). Nothing was saved."""

    status = 422
    code = "invalid_input"

    def __init__(self, body: Mapping[str, Any]) -> None:
        super().__init__("branding submission is invalid")
        self._body = copy.deepcopy(dict(body))

    @property
    def fields(self) -> list[dict[str, str]]:
        return list(self._body.get("fields", []))

    @property
    def pairs(self) -> list[dict[str, Any]]:
        return list(self._body.get("pairs", []))

    def body(self) -> dict[str, Any]:
        return copy.deepcopy(self._body)


class BrandingNotRecorded(BrandingServiceError):
    """503 ``not_recorded``: the Audit_Log entry failed, so nothing was saved (Req 24.11)."""

    status = 503
    code = "not_recorded"

    def __init__(self, action: str) -> None:
        super().__init__(NOT_RECORDED_MESSAGE)
        self.action = action


def version_conflict_body(exc: BrandingVersionConflict) -> dict[str, Any]:
    """409 body: ``{"error": "version_conflict", "message", "current_version"}``."""
    return {"error": "version_conflict", "message": VERSION_CONFLICT_MESSAGE, "current_version": exc.current_version}


def _invalid(level: Level, problems: tuple[FieldProblem, ...]) -> BrandingInvalid:
    return BrandingInvalid(ValidationResult(level=level, problems=problems, pairs=(), values={}).body())


def _asset_unavailable(level: Level, exc: BrandAssetUnavailable) -> BrandingInvalid:
    problems = tuple(FieldProblem(name, RULE_ASSET_UNAVAILABLE, _ASSET_UNAVAILABLE_MESSAGE) for name in exc.fields)
    return _invalid(level, problems)


# --------------------------------------------------------------------------- #
# Collaborators and results
# --------------------------------------------------------------------------- #


class AlertSink(Protocol):
    """What the service needs from :class:`ddi_ai.security.alerts.AlertDispatcher`."""

    async def send_alert(self, kind: str, payload: Mapping[str, Any]) -> object: ...


@dataclass(frozen=True, slots=True)
class OrgNames:
    """Org-resolved names (Org_Branding else Default_Branding), never a user's override."""

    product_name: str
    wordmark_dot: bool
    tagline: str
    assistant_name: str


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _user_id(value: object) -> str:
    """Canonical account id. Branding overrides belong to platform accounts (UUIDs) only."""
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError):
        raise ValueError("user_id is not a platform account id") from None


def _actor(value: object) -> str | None:
    return None if value is None else str(value)


def _require_version(stored: int, expected: object) -> int:
    if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
        raise ValueError("version must be a whole number >= 0")
    if expected != stored:
        raise BrandingVersionConflict(stored)
    return expected


def _has_email(value: Any) -> bool:
    """Whether the Audit_Log's ``_no_email`` guard would refuse any string in ``value``."""
    if isinstance(value, str):
        try:
            _no_email(value, "details")
        except AuditEntryError:
            return True
        return False
    if isinstance(value, Mapping):
        return any(_has_email(k) or _has_email(v) for k, v in value.items())
    if isinstance(value, list | tuple):
        return any(_has_email(item) for item in value)
    return False


def audit_value(value: Any) -> Any:
    """A stored value as recorded in an audit entry: unset, redacted or a copy."""
    if value is _MISSING:
        return dict(UNSET_VALUE)
    if _has_email(value):
        return dict(REDACTED_VALUE)
    return copy.deepcopy(value)


def _canon(value: Any) -> str:
    if value is _MISSING:
        return "\x00unset"
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def value_changes(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[dict[str, Any]]:
    """``[{"field", "previous", "new"}]`` for every value field that differs, registry order."""
    out: list[dict[str, Any]] = []
    for name in VALUE_FIELDS:
        old, new = before.get(name, _MISSING), after.get(name, _MISSING)
        if _canon(old) != _canon(new):
            out.append({"field": name, "previous": audit_value(old), "new": audit_value(new)})
    return out


# --------------------------------------------------------------------------- #
# Service
# --------------------------------------------------------------------------- #


class BrandingService:
    """Branding reads, validated writes, uploads and audit (see the module docstring).

    ``default`` is the loaded Default_Branding (``create_app`` loads it once at startup).
    ``storage`` is the private file storage for Brand_Assets; without it uploads raise
    :class:`~ddi_ai.branding.assets.AssetStorageError`. ``alerts`` (an ``AlertDispatcher``) is
    optional and used for the replaced-Default alert and for audit-failure alerts.
    """

    def __init__(
        self,
        store: BrandingStore,
        default: DefaultBranding,
        *,
        storage: FileStorage | None = None,
        allowed_fonts: tuple[str, ...] | list[str] | None = None,
        allowed_glyphs: tuple[str, ...] | list[str] | None = None,
        alerts: AlertSink | None = None,
        max_bytes: int = assets.DEFAULT_MAX_BYTES,
        max_px: int = assets.DEFAULT_MAX_PX,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.store = store
        self.default = default
        self.storage = storage
        if allowed_fonts is None:
            from ddi_ai.config.schema import BrandingSection

            allowed_fonts = BrandingSection().allowed_fonts
        self.allowed_fonts = tuple(allowed_fonts)
        self.allowed_glyphs = tuple(allowed_glyphs) if allowed_glyphs is not None else load_icon_glyphs()
        self.alerts = alerts
        self.max_bytes = max_bytes
        self.max_px = max_px
        self.clock = clock
        self._default_values = default.values()

    @classmethod
    def from_config(
        cls,
        config: Any,
        store: BrandingStore,
        *,
        default: DefaultBranding | None = None,
        storage: FileStorage | None = None,
        alerts: AlertSink | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> BrandingService:
        """A service with the ``branding`` config section's lists and limits."""
        section = config.branding
        return cls(
            store,
            default if default is not None else load_configured_default_branding(config),
            storage=storage,
            allowed_fonts=tuple(section.allowed_fonts),
            allowed_glyphs=load_icon_glyphs(resolve_repo_path(section.icon_set_file)),
            alerts=alerts,
            max_bytes=section.asset_max_bytes,
            max_px=section.asset_max_px,
            clock=clock,
        )

    # ------------------------------------------------------------- basics

    @property
    def default_version(self) -> str:
        """``default_version`` of the effective endpoint: ``sha256:<hex of default.json>``."""
        return DEFAULT_VERSION_PREFIX + self.default.default_version

    def _now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return value

    def _context(
        self,
        org: OrgBrandingRecord,
        lookup: Callable[[str], AssetInfo | None],
        *,
        override: Mapping[str, Any] | None = None,
        user_id: str | None = None,
    ) -> ValidationContext:
        return ValidationContext(
            default=self._default_values,
            org=org.as_org(),
            override=override,
            user_id=user_id,
            allowed_fonts=self.allowed_fonts,
            allowed_glyphs=self.allowed_glyphs,
            lookup_asset=lookup,
        )

    async def _asset_lookup(
        self, fields: object, extra: BrandAssetRecord | None = None
    ) -> Callable[[str], AssetInfo | None]:
        """A sync lookup over the Brand_Asset rows that ``fields`` references (read once)."""
        wanted: set[str] = set()
        if isinstance(fields, Mapping):
            for name in ASSET_FIELDS:
                ref = fields.get(name)
                if isinstance(ref, Mapping):
                    asset_id = parse_asset_id(ref.get(ASSET_REF_KEY))
                    if asset_id is not None:
                        wanted.add(asset_id)
        rows: dict[str, BrandAssetRecord] = dict(await self.store.assets(wanted)) if wanted else {}
        if extra is not None:
            rows[extra.id] = extra

        def lookup(asset_id: str) -> AssetInfo | None:
            row = rows.get(asset_id)
            return row.info() if row is not None else None

        return lookup

    # ------------------------------------------------------------- presentation

    def _default_asset_view(self, name: str) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": "default", "field": name}
        if name == ROLE_LOGO:
            out["rep_color"] = self.default.logo_rep_color
            out["opaque"] = self.default.logo_opaque
        return out

    @staticmethod
    def _asset_view(name: str, row: BrandAssetRecord) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": "asset", "asset_id": row.id, "url": ASSET_URL_PREFIX + row.id}
        if name == ROLE_LOGO:
            out["rep_color"] = row.rep_color
            out["opaque"] = row.opaque
        return out

    async def _present_assets(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """Response shapes of the Brand_Asset fields present in ``values``."""
        names = [name for name in ASSET_FIELDS if name in values]
        refs = asset_refs({name: values[name] for name in names})
        rows = await self.store.assets(refs.values()) if refs else {}
        out: dict[str, Any] = {}
        for name in names:
            row = rows.get(refs[name]) if name in refs else None
            # A missing row cannot be committed (store reference check); the Default stands in.
            out[name] = self._asset_view(name, row) if row is not None else self._default_asset_view(name)
        return out

    async def _effective_body(self, org: OrgBrandingRecord, override: Mapping[str, Any], version: int) -> dict[str, Any]:
        effective = resolve_effective(self._default_values, org.as_org(), override)
        body = effective.to_dict()
        fields = body["fields"]
        presented = await self._present_assets({name: fields[name]["value"] for name in ASSET_FIELDS})
        for name, value in presented.items():
            fields[name]["value"] = value
        body["version"] = version
        body["default_version"] = self.default_version
        return body

    async def _org_body(self, org: OrgBrandingRecord) -> dict[str, Any]:
        values = org.values
        presented = await self._present_assets(values)
        fields: dict[str, Any] = {}
        for name in VALUE_FIELDS:
            if name in values:
                fields[name] = {"value": presented[name] if name in presented else copy.deepcopy(values[name])}
            else:
                fields[name] = dict(UNSET_VALUE)
        resolved = resolve_org(self._default_values, org.as_org())
        return {
            "fields": fields,
            "locked_fields": list(org.locked_fields),
            "version": org.version,
            # Org colour fields resolved from a replaced Default_Branding (Error Handling).
            "replaced_colour_fields": list(resolved.org_replaced_colour_fields),
        }

    # ------------------------------------------------------------- reads

    async def public(self) -> dict[str, Any]:
        """``{"fields": {name: value}}`` for the 16 public fields, Org else Default (Req 24.1)."""
        org = await self.store.org()
        view = public_view(self._default_values, org.as_org())
        view.update(await self._present_assets(view))
        return {"fields": view}

    async def effective(self, user_id: object) -> dict[str, Any]:
        """The user's Effective_Branding body of ``GET /api/branding/effective`` (Req 24.2)."""
        key = _user_id(user_id)
        org = await self.store.org()
        override = await self.store.override(key)
        return await self._effective_body(org, override.values, override.version)

    async def org_settings(self) -> dict[str, Any]:
        """``{"fields": {name: {"value"} | {"unset": true}}, "locked_fields", "version", ...}`` (Req 24.3)."""
        return await self._org_body(await self.store.org())

    async def org_names(self) -> OrgNames:
        """Org-resolved Product_Name, Wordmark dot, Tagline and assistant name."""
        resolved = resolve_org(self._default_values, (await self.store.org()).as_org())
        return OrgNames(
            product_name=resolved.value("product_name"),
            wordmark_dot=resolved.value("wordmark_dot"),
            tagline=resolved.value("tagline"),
            assistant_name=resolved.value("assistant_name"),
        )

    async def milestone_default(self) -> str:
        """Org-resolved ``milestone_default`` (Org_Branding else Default_Branding; Req 10.10)."""
        resolved = resolve_org(self._default_values, (await self.store.org()).as_org())
        return str(resolved.value("milestone_default"))

    async def check_default_compatibility(self) -> tuple[str, ...]:
        """Startup: Org colour fields that fail against the current Default_Branding.

        Resolution already takes them from the Default_Branding. When there are any, an error
        is logged and an ``admin_alerts`` row is raised (never raises for the alert).
        """
        org = await self.store.org()
        fields = resolve_org(self._default_values, org.as_org()).org_replaced_colour_fields
        if not fields:
            return ()
        logger.error(
            "stored Org_Branding colours fail the Contrast_Check with the current Default_Branding; "
            "resolving %s from Default_Branding until an Admin saves passing colours",
            ", ".join(fields),
        )
        if self.alerts is not None:
            try:
                await self.alerts.send_alert(
                    ALERT_ORG_CONTRAST_REPLACED,
                    {"fields": list(fields), "default_version": self.default_version, "org_version": org.version},
                )
            except Exception as exc:  # noqa: BLE001 - the log line above stays
                logger.error("branding contrast alert not raised (%s)", type(exc).__name__)
        return tuple(fields)

    # ------------------------------------------------------------- store writes

    async def _not_recorded(self, action: str, actor_id: object, target_id: object | None = None) -> BrandingNotRecorded:
        logger.error("branding change %s refused: audit entry could not be written", action)
        notify = getattr(self.alerts, "audit_write_failed", None)
        if notify is not None:
            try:
                await notify(action, actor_id=_actor(actor_id), target_id=_actor(target_id))
            except Exception:  # noqa: BLE001 - the refusal must still be returned
                logger.exception("audit-failure alert for %s could not be sent", action)
        return BrandingNotRecorded(action)

    async def _write_org(
        self,
        action: str,
        actor_id: object,
        *,
        expected_version: int,
        values: Mapping[str, Any],
        locked_fields: list[str],
        new_asset: BrandAssetRecord | None = None,
        audit: AuditEntry,
    ) -> int:
        try:
            return await self.store.save_org(
                expected_version=expected_version,
                values=values,
                locked_fields=locked_fields,
                actor_id=_actor(actor_id),
                new_asset=new_asset,
                audit=[audit],
            )
        except BrandAssetUnavailable as exc:
            raise _asset_unavailable(LEVEL_ORG, exc) from None
        except AuditError:
            raise await self._not_recorded(action, actor_id) from None

    async def _write_override(
        self,
        user_key: str,
        *,
        expected_version: int,
        values: Mapping[str, Any],
        new_asset: BrandAssetRecord | None = None,
    ) -> int:
        try:
            return await self.store.save_override(
                user_key, expected_version=expected_version, values=values, new_asset=new_asset
            )
        except BrandAssetUnavailable as exc:
            raise _asset_unavailable(LEVEL_USER, exc) from None

    def _entry(
        self,
        action: str,
        actor_id: object,
        details: Mapping[str, Any],
        *,
        target_id: str | None = None,
        source_ip: str | None = None,
    ) -> AuditEntry:
        return AuditEntry(
            action=action,
            outcome="success",
            actor_id=_actor(actor_id),
            target_id=target_id,
            source_ip=source_ip,
            details=details,
        )

    def _org_change_entry(
        self,
        actor_id: object,
        before: OrgBrandingRecord,
        values: Mapping[str, Any],
        locks: list[str],
        source_ip: str | None,
    ) -> AuditEntry:
        changes = value_changes(before.values, values)
        previous_locks = list(before.locked_fields)
        if previous_locks != locks:
            if not changes:
                return self._entry(
                    ACTION_ORG_LOCKS_CHANGED, actor_id, {"previous": previous_locks, "new": list(locks)}, source_ip=source_ip
                )
            changes.append({"field": LOCKED_FIELDS, "previous": previous_locks, "new": list(locks)})
        return self._entry(ACTION_ORG_CHANGED, actor_id, {"changes": changes}, source_ip=source_ip)

    # ------------------------------------------------------------- Org_Branding

    async def save_org(
        self, actor_id: object, version: int, fields: Mapping[str, Any], *, source_ip: str | None = None
    ) -> dict[str, Any]:
        """Validate and save an Admin's partial Org_Branding submission; returns ``{version, org}``.

        Raises :class:`BrandingInvalid` (422), :class:`~ddi_ai.branding.store.BrandingVersionConflict`
        (409) or :class:`BrandingNotRecorded` (503). Nothing is saved on any of them.
        """
        org = await self.store.org()
        _require_version(org.version, version)
        ctx = self._context(org, await self._asset_lookup(fields))
        result = validate_submission(LEVEL_ORG, fields, ctx)
        if not result.ok:
            raise BrandingInvalid(result.body())
        values = copy.deepcopy(dict(result.stored_values))
        locks = list(result.stored_locks)
        entry = self._org_change_entry(actor_id, org, values, locks, source_ip)
        new_version = await self._write_org(
            entry.action, actor_id, expected_version=version, values=values, locked_fields=locks, audit=entry
        )
        saved = OrgBrandingRecord(values=values, locked_fields=tuple(locks), version=new_version)
        return {"version": new_version, "org": await self._org_body(saved)}

    async def reset_org(self, actor_id: object, version: int, *, source_ip: str | None = None) -> dict[str, Any]:
        """Reset to LUIM defaults: clear every Org field and every lock (Req 21.6).

        Stored overrides are left unchanged. Returns ``{version, org}``.
        """
        org = await self.store.org()
        _require_version(org.version, version)
        changes = [
            {"field": name, "previous": audit_value(org.values[name]), "new": dict(UNSET_VALUE)}
            for name in VALUE_FIELDS
            if name in org.values
        ]
        if org.locked_fields:
            changes.append({"field": LOCKED_FIELDS, "previous": list(org.locked_fields), "new": []})
        entry = self._entry(ACTION_ORG_RESET, actor_id, {"changes": changes}, source_ip=source_ip)
        new_version = await self._write_org(
            ACTION_ORG_RESET, actor_id, expected_version=version, values={}, locked_fields=[], audit=entry
        )
        return {"version": new_version, "org": await self._org_body(OrgBrandingRecord(version=new_version))}

    # ------------------------------------------------------------- overrides

    async def save_override(self, user_id: object, version: int, fields: Mapping[str, Any]) -> dict[str, Any]:
        """Validate and save the user's partial override submission; returns ``{version, effective}``.

        Raises :class:`BrandingInvalid` (422) or
        :class:`~ddi_ai.branding.store.BrandingVersionConflict` (409); nothing is saved.
        """
        key = _user_id(user_id)
        org = await self.store.org()
        stored = await self.store.override(key)
        _require_version(stored.version, version)
        ctx = self._context(org, await self._asset_lookup(fields), override=stored.values, user_id=key)
        result = validate_submission(LEVEL_USER, fields, ctx)
        if not result.ok:
            raise BrandingInvalid(result.body())
        values = copy.deepcopy(dict(result.stored_values))
        new_version = await self._write_override(key, expected_version=version, values=values)
        return {"version": new_version, "effective": await self._effective_body(org, values, new_version)}

    async def reset_override(self, user_id: object, version: int) -> dict[str, Any]:
        """Reset to organisation branding: delete every field of the user's override (Req 21.5).

        Org_Branding and every other override are untouched. Returns ``{version, effective}``.
        """
        key = _user_id(user_id)
        org = await self.store.org()
        new_version = await self._write_override(key, expected_version=version, values={})
        return {"version": new_version, "effective": await self._effective_body(org, {}, new_version)}

    async def admin_reset_override(
        self, actor_id: object, user_id: object, *, source_ip: str | None = None
    ) -> None:
        """An Admin deletes another user's override (Req 24.6).

        The audit entry names the Admin and the target user and holds no field values. It is
        written whether or not the user has an override, so the outcome does not reveal it
        (Req 24.10). Raises :class:`BrandingNotRecorded` when the entry cannot be written.
        """
        key = _user_id(user_id)
        entry = self._entry(ACTION_OVERRIDE_ADMIN_RESET, actor_id, {}, target_id=key, source_ip=source_ip)
        try:
            await self.store.clear_override(key, audit=[entry])
        except AuditError:
            raise await self._not_recorded(ACTION_OVERRIDE_ADMIN_RESET, actor_id, key) from None

    # ------------------------------------------------------------- uploads

    def _discard(self, key: str) -> None:
        assert self.storage is not None
        try:
            self.storage.delete(key)
        except Exception:  # noqa: BLE001 - never mask the original failure
            logger.warning("brand asset cleanup failed for %s", key, exc_info=True)

    async def upload_asset(
        self,
        level: Level,
        role: str,
        data: bytes,
        *,
        version: int,
        actor_id: object,
        source_ip: str | None = None,
    ) -> dict[str, Any]:
        """Store an uploaded Logo, Brand_Mark or Hero_Art and set it on the branding (Req 23).

        ``level`` is ``"org"`` (``actor_id`` = the Admin) or ``"user"`` (``actor_id`` = the
        user whose override receives the asset). The file is checked and re-encoded
        (:func:`~ddi_ai.branding.assets.store_asset`), then one transaction inserts the
        ``brand_assets`` row, sets the field with a compare-and-set on ``version`` and, for
        the Org, writes ``branding.org.asset_uploaded``. The previous asset of that field is
        no longer referenced and the GC job removes it (Req 23.8).

        On any failure no file from the upload is kept (Req 23.10). Raises
        :class:`~ddi_ai.branding.assets.AssetRejected` (422, the failed check),
        :class:`~ddi_ai.branding.assets.AssetStorageError`, :class:`BrandingInvalid`,
        :class:`~ddi_ai.branding.store.BrandingVersionConflict` or :class:`BrandingNotRecorded`.
        Returns ``{asset_id, version, org}`` or ``{asset_id, version, effective}``.
        """
        if level not in (LEVEL_ORG, LEVEL_USER):
            raise ValueError("level must be 'org' or 'user'")
        if role not in ROLES:
            raise ValueError(f"unknown Brand_Asset role {role!r}")
        if not isinstance(data, bytes | bytearray | memoryview):
            raise TypeError("data must be bytes")
        if self.storage is None:
            raise AssetStorageError("no Brand_Asset storage is configured")

        org = await self.store.org()
        key: str | None = None
        current: Mapping[str, Any]
        if level == LEVEL_USER:
            key = _user_id(actor_id)
            override = await self.store.override(key)
            _require_version(override.version, version)
            if role in org.locked_fields:  # refuse before any file is written
                raise _invalid(LEVEL_USER, (FieldProblem(role, RULE_LOCKED_FIELD, _LOCKED_MESSAGE),))
            current = override.values
        else:
            _require_version(org.version, version)
            current = org.values

        stored = await asyncio.to_thread(
            assets.store_asset, self.storage, bytes(data), role, max_bytes=self.max_bytes, max_px=self.max_px
        )
        try:
            record = asset_record(
                stored,
                owner_kind="user" if key is not None else "org",
                owner_user_id=key,
                uploaded_by=key if key is not None else actor_id,
                created_at=self._now(),
            )
            ref = {ASSET_REF_KEY: record.id}
            ctx = self._context(
                org,
                await self._asset_lookup({}, extra=record),
                override=current if key is not None else None,
                user_id=key,
            )
            # An image changes no colour, so only field problems count (owner, role, locks).
            result = validate_submission(level, {role: ref}, ctx)
            if result.problems:
                raise _invalid(level, result.problems)
            values = copy.deepcopy(dict(current))
            previous = values.get(role, _MISSING)
            values[role] = ref
            if key is None:
                entry = self._entry(
                    ACTION_ORG_ASSET_UPLOADED,
                    actor_id,
                    {"field": role, "previous": audit_value(previous), "new": dict(ref)},
                    source_ip=source_ip,
                )
                new_version = await self._write_org(
                    ACTION_ORG_ASSET_UPLOADED,
                    actor_id,
                    expected_version=version,
                    values=values,
                    locked_fields=list(org.locked_fields),
                    new_asset=record,
                    audit=entry,
                )
            else:
                new_version = await self._write_override(
                    key, expected_version=version, values=values, new_asset=record
                )
        except BaseException:
            self._discard(stored.storage_key)
            raise

        # Committed: from here on the file belongs to the saved row and is never discarded.
        if key is None:
            saved = OrgBrandingRecord(values=values, locked_fields=tuple(org.locked_fields), version=new_version)
            return {"asset_id": record.id, "version": new_version, "org": await self._org_body(saved)}
        return {
            "asset_id": record.id,
            "version": new_version,
            "effective": await self._effective_body(org, values, new_version),
        }


__all__ = [
    "ACTION_ORG_ASSET_UPLOADED",
    "ACTION_ORG_CHANGED",
    "ACTION_ORG_LOCKS_CHANGED",
    "ACTION_ORG_RESET",
    "ACTION_OVERRIDE_ADMIN_RESET",
    "ALERT_ORG_CONTRAST_REPLACED",
    "ASSET_URL_PREFIX",
    "AlertSink",
    "AssetRejected",
    "AssetStorageError",
    "BrandingInvalid",
    "BrandingNotRecorded",
    "BrandingService",
    "BrandingServiceError",
    "BrandingVersionConflict",
    "OrgNames",
    "audit_value",
    "value_changes",
    "version_conflict_body",
]
