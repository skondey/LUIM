"""Task 3.2: Branding_Service, audit entries, startup checks and the asset GC job.

Example tests over :class:`InMemoryBrandingStore`, :class:`InMemoryAuditStore` and local file
storage (design Part A, C; Req 3.5, 3.9, 21.5, 21.6, 23.7, 23.8, 23.10, 24.5, 24.6, 24.11,
31.9). The stateful properties 3, 4, 7 and 8 are task 3.3.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ddi_ai.branding import assets as a
from ddi_ai.branding import defaults, fonts
from ddi_ai.branding.defaults import DefaultBranding, DefaultBrandingError, load_default_branding
from ddi_ai.branding.fonts import MissingFontError
from ddi_ai.branding.resolve import PUBLIC_FIELDS
from ddi_ai.branding.service import (
    ACTION_ORG_ASSET_UPLOADED,
    ACTION_ORG_CHANGED,
    ACTION_ORG_LOCKS_CHANGED,
    ACTION_ORG_RESET,
    ACTION_OVERRIDE_ADMIN_RESET,
    ALERT_ORG_CONTRAST_REPLACED,
    BrandingInvalid,
    BrandingNotRecorded,
    BrandingService,
    BrandingVersionConflict,
)
from ddi_ai.branding.startup import check_branding_startup
from ddi_ai.branding.store import InMemoryBrandingStore
from ddi_ai.config.schema import BrandingSection
from ddi_ai.security.audit import InMemoryAuditStore
from ddi_ai.storage.files import LocalFileStorage
from tests.fixtures.branding.default_tree import write_default_branding_tree, write_test_font_manifest
from tests.fixtures.branding.logos import png_bytes, starfield_logo

NOW = datetime(2027, 1, 20, 10, 0, tzinfo=UTC)
ADMIN = str(uuid.uuid4())
USER = str(uuid.uuid4())
OTHER = str(uuid.uuid4())


class _Alerts:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.audit_failures: list[str] = []

    async def send_alert(self, kind: str, payload: Mapping[str, Any]) -> None:
        self.sent.append((kind, dict(payload)))

    async def audit_write_failed(self, action: str, **_: Any) -> None:
        self.audit_failures.append(action)


@pytest.fixture
def default(default_branding_tree: Any) -> DefaultBranding:
    return load_default_branding(default_branding_tree.default_file, default_branding_tree.asset_root)


@pytest.fixture
def audit() -> InMemoryAuditStore:
    return InMemoryAuditStore()


@pytest.fixture
def store(audit: InMemoryAuditStore) -> InMemoryBrandingStore:
    return InMemoryBrandingStore(audit=audit.append, clock=lambda: NOW)


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


@pytest.fixture
def alerts() -> _Alerts:
    return _Alerts()


@pytest.fixture
def service(
    store: InMemoryBrandingStore, default: DefaultBranding, storage: LocalFileStorage, alerts: _Alerts
) -> BrandingService:
    return BrandingService(store, default, storage=storage, alerts=alerts, clock=lambda: NOW)


def _logo() -> bytes:
    return png_bytes(starfield_logo())


def _stored_assets(storage: LocalFileStorage) -> list[str]:
    return storage.list(a.STORAGE_PREFIX.rstrip("/"))


# ------------------------------------------------------------------ reads


async def test_public_returns_the_sixteen_fields_with_default_images(service: BrandingService) -> None:
    body = await service.public()

    assert list(body["fields"]) == list(PUBLIC_FIELDS)
    logo = body["fields"]["logo"]
    assert logo["kind"] == "default" and logo["field"] == "logo"
    assert logo["rep_color"] == service.default.logo_rep_color and logo["opaque"] is service.default.logo_opaque
    assert body["fields"]["brand_mark"] == {"kind": "default", "field": "brand_mark"}


async def test_effective_has_sources_version_and_default_version(service: BrandingService) -> None:
    body = await service.effective(USER)

    assert body["version"] == 0 and body["override"] == {} and body["locked_fields"] == []
    assert body["default_version"] == "sha256:" + service.default.default_version
    assert body["fields"]["product_name"]["source"] == "default"


# ------------------------------------------------------------------ Org writes and audit


async def test_save_org_saves_and_audits_previous_and_new_values(
    service: BrandingService, store: InMemoryBrandingStore, audit: InMemoryAuditStore
) -> None:
    result = await service.save_org(ADMIN, 0, {"product_name": "Acme Learn"}, source_ip="203.0.113.7")

    assert result["version"] == 1
    assert result["org"]["fields"]["product_name"] == {"value": "Acme Learn"}
    assert result["org"]["fields"]["tagline"] == {"unset": True}
    assert (await store.org()).values == {"product_name": "Acme Learn"}
    [entry] = list(audit.records)
    assert (entry.action, entry.actor_id, entry.outcome) == (ACTION_ORG_CHANGED, ADMIN, "success")
    assert entry.details == {"changes": [{"field": "product_name", "previous": {"unset": True}, "new": "Acme Learn"}]}


async def test_audit_redacts_values_that_contain_an_email(
    service: BrandingService, audit: InMemoryAuditStore
) -> None:
    await service.save_org(ADMIN, 0, {"footer_text": "Questions? help@example.com"})

    [entry] = list(audit.records)
    assert entry.details["changes"] == [{"field": "footer_text", "previous": {"unset": True}, "new": {"redacted": True}}]


async def test_lock_only_change_writes_locks_changed(service: BrandingService, audit: InMemoryAuditStore) -> None:
    await service.save_org(ADMIN, 0, {"locked_fields": ["tagline"]})

    [entry] = list(audit.records)
    assert entry.action == ACTION_ORG_LOCKS_CHANGED
    assert entry.details == {"previous": [], "new": ["tagline"]}


async def test_stale_version_and_invalid_submission_save_nothing(
    service: BrandingService, store: InMemoryBrandingStore, audit: InMemoryAuditStore
) -> None:
    await service.save_org(ADMIN, 0, {"product_name": "Acme Learn"})

    with pytest.raises(BrandingVersionConflict) as conflict:
        await service.save_org(ADMIN, 0, {"product_name": "Other"})
    assert conflict.value.current_version == 1

    with pytest.raises(BrandingInvalid) as invalid:
        await service.save_org(ADMIN, 1, {"product_name": "", "unknown": 1})
    assert {(f["name"], f["rule"]) for f in invalid.value.fields} == {
        ("product_name", "too_short"),
        ("unknown", "unknown_field"),
    }

    org = await store.org()
    assert (org.version, dict(org.values)) == (1, {"product_name": "Acme Learn"})
    assert len(list(audit.records)) == 1


async def test_audit_failure_saves_nothing_and_alerts(
    service: BrandingService, store: InMemoryBrandingStore, audit: InMemoryAuditStore, alerts: _Alerts
) -> None:
    audit.unavailable = True

    with pytest.raises(BrandingNotRecorded) as refused:
        await service.save_org(ADMIN, 0, {"product_name": "Acme Learn"})

    assert refused.value.status == 503 and refused.value.code == "not_recorded"
    assert (await store.org()).version == 0
    assert alerts.audit_failures == [ACTION_ORG_CHANGED]


async def test_reset_org_clears_fields_and_locks_and_keeps_overrides(
    service: BrandingService, store: InMemoryBrandingStore, audit: InMemoryAuditStore
) -> None:
    await service.save_org(ADMIN, 0, {"product_name": "Acme Learn", "locked_fields": ["tagline"]})
    await service.save_override(USER, 0, {"workspace_label": "Mine"})

    result = await service.reset_org(ADMIN, 1)

    org = await store.org()
    assert (org.version, dict(org.values), org.locked_fields) == (2, {}, ())
    assert result["org"]["locked_fields"] == []
    assert (await store.override(USER)).values == {"workspace_label": "Mine"}
    entry = list(audit.records)[-1]
    assert entry.action == ACTION_ORG_RESET
    assert entry.details == {
        "changes": [
            {"field": "product_name", "previous": "Acme Learn", "new": {"unset": True}},
            {"field": "locked_fields", "previous": ["tagline"], "new": []},
        ]
    }


# ------------------------------------------------------------------ overrides


async def test_override_save_reset_and_refusals(service: BrandingService, store: InMemoryBrandingStore) -> None:
    await service.save_org(ADMIN, 0, {"locked_fields": ["tagline"]})

    saved = await service.save_override(USER, 0, {"workspace_label": "Mine"})
    assert saved["version"] == 1
    assert saved["effective"]["fields"]["workspace_label"] == {"value": "Mine", "source": "user"}

    with pytest.raises(BrandingInvalid) as invalid:
        await service.save_override(USER, 1, {"assistant_name": "Bot", "tagline": "x"})
    assert {(f["name"], f["rule"]) for f in invalid.value.fields} == {
        ("assistant_name", "org_only_field"),
        ("tagline", "locked_field"),
    }

    reset = await service.reset_override(USER, 1)
    assert reset["version"] == 2 and reset["effective"]["override"] == {}
    assert (await store.override(USER)).values == {}


async def test_admin_reset_audits_without_values_whether_or_not_an_override_exists(
    service: BrandingService, store: InMemoryBrandingStore, audit: InMemoryAuditStore
) -> None:
    await service.save_override(USER, 0, {"workspace_label": "Mine"})

    await service.admin_reset_override(ADMIN, USER)
    await service.admin_reset_override(ADMIN, OTHER)  # no override: same outcome

    first, second = list(audit.records)
    for entry, target in ((first, USER), (second, OTHER)):
        assert (entry.action, entry.actor_id, entry.target_id, entry.details) == (
            ACTION_OVERRIDE_ADMIN_RESET,
            ADMIN,
            target,
            {},
        )
    override = await store.override(USER)
    assert (override.values, override.version) == ({}, 2)


# ------------------------------------------------------------------ uploads


async def test_org_logo_upload_stores_sets_and_audits(
    service: BrandingService, store: InMemoryBrandingStore, storage: LocalFileStorage, audit: InMemoryAuditStore
) -> None:
    result = await service.upload_asset("org", "logo", _logo(), version=0, actor_id=ADMIN)

    asset_id = result["asset_id"]
    row = await store.asset(asset_id)
    assert row is not None and row.owner_kind == "org" and row.rep_color is not None
    assert storage.exists(row.storage_key)
    assert result["org"]["fields"]["logo"]["value"] == {
        "kind": "asset",
        "asset_id": asset_id,
        "url": f"/api/branding/assets/{asset_id}",
        "rep_color": row.rep_color,
        "opaque": row.opaque,
    }
    [entry] = list(audit.records)
    assert entry.action == ACTION_ORG_ASSET_UPLOADED
    assert entry.details == {"field": "logo", "previous": {"unset": True}, "new": {"asset_id": asset_id}}


async def test_rejected_or_unsaved_uploads_keep_no_file(
    service: BrandingService, store: InMemoryBrandingStore, storage: LocalFileStorage, audit: InMemoryAuditStore
) -> None:
    with pytest.raises(a.AssetRejected) as rejected:
        await service.upload_asset("org", "logo", b"<svg xmlns='http://www.w3.org/2000/svg'/>", version=0, actor_id=ADMIN)
    assert rejected.value.reason == a.REASON_FORMAT

    audit.unavailable = True  # the row and the field would be saved, the audit entry fails
    with pytest.raises(BrandingNotRecorded):
        await service.upload_asset("org", "hero_art", _logo(), version=0, actor_id=ADMIN)

    assert _stored_assets(storage) == []
    assert await store.asset_rows() == []
    assert (await store.org()).version == 0


async def test_user_upload_to_a_locked_field_is_refused_before_storing(
    service: BrandingService, storage: LocalFileStorage
) -> None:
    await service.save_org(ADMIN, 0, {"locked_fields": ["brand_mark"]})

    with pytest.raises(BrandingInvalid) as invalid:
        await service.upload_asset("user", "brand_mark", _logo(), version=0, actor_id=USER)

    assert [(f["name"], f["rule"]) for f in invalid.value.fields] == [("brand_mark", "locked_field")]
    assert _stored_assets(storage) == []


async def test_user_upload_replaces_the_previous_asset(service: BrandingService, store: InMemoryBrandingStore) -> None:
    first = await service.upload_asset("user", "hero_art", _logo(), version=0, actor_id=USER)
    second = await service.upload_asset("user", "hero_art", _logo(), version=1, actor_id=USER)

    override = await store.override(USER)
    assert override.values == {"hero_art": {"asset_id": second["asset_id"]}}
    assert second["effective"]["fields"]["hero_art"]["source"] == "user"
    assert first["asset_id"] != second["asset_id"]


# ------------------------------------------------------------------ names and replaced defaults


async def test_org_names_are_org_resolved(service: BrandingService) -> None:
    await service.save_org(ADMIN, 0, {"product_name": "Acme Learn"})
    await service.save_override(USER, 0, {"product_name": "Mine"})

    names = await service.org_names()

    assert names.product_name == "Acme Learn"
    assert names.assistant_name == service.default.value("assistant_name")


async def test_org_colours_failing_a_replaced_default_are_alerted(
    service: BrandingService, store: InMemoryBrandingStore, alerts: _Alerts
) -> None:
    background = service.default.value("background")
    # Stored directly: as if these passed against an earlier Default_Branding.
    await store.save_org(expected_version=0, values={"text": background}, locked_fields=[], actor_id=ADMIN)

    fields = await service.check_default_compatibility()

    assert fields == ("text",)
    assert [kind for kind, _ in alerts.sent] == [ALERT_ORG_CONTRAST_REPLACED]
    assert alerts.sent[0][1]["fields"] == ["text"]
    settings = await service.org_settings()
    assert settings["replaced_colour_fields"] == ["text"]
    assert (await service.public())["fields"]["text"] == service.default.value("text")


async def test_compatible_org_raises_no_alert(service: BrandingService, alerts: _Alerts) -> None:
    assert await service.check_default_compatibility() == ()
    assert alerts.sent == []


# ------------------------------------------------------------------ GC job


async def test_gc_job_removes_replaced_assets_only(
    service: BrandingService, store: InMemoryBrandingStore, storage: LocalFileStorage
) -> None:
    from ddi_ai.workers.branding import AssetGcJobs

    old = await service.upload_asset("org", "brand_mark", _logo(), version=0, actor_id=ADMIN)
    new = await service.upload_asset("org", "brand_mark", _logo(), version=1, actor_id=ADMIN)
    old_row = await store.asset(old["asset_id"])
    assert old_row is not None

    counts = await AssetGcJobs(store, storage, clock=lambda: NOW + timedelta(hours=2)).gc_assets()

    assert counts == {"selected": 1, "deleted_files": 1, "deleted_rows": 1, "failed": 0}
    assert await store.asset(old["asset_id"]) is None and not storage.exists(old_row.storage_key)
    kept = await store.asset(new["asset_id"])
    assert kept is not None and storage.exists(kept.storage_key)


class _StaleSnapshot:
    """The branding store as seen by a GC run whose snapshot predates a new reference."""

    def __init__(self, store: InMemoryBrandingStore) -> None:
        self.store = store

    async def asset_rows(self) -> list[a.BrandAssetRecord]:
        return await self.store.asset_rows()

    async def stored_branding_values(self) -> list[Mapping[str, Any]]:
        return []

    async def delete_asset_row(self, asset_id: str, *, before_delete: Any = None) -> bool:
        return await self.store.delete_asset_row(asset_id, before_delete=before_delete)


async def test_gc_keeps_the_file_when_the_recheck_finds_a_reference(
    service: BrandingService, store: InMemoryBrandingStore, storage: LocalFileStorage
) -> None:
    uploaded = await service.upload_asset("org", "logo", _logo(), version=0, actor_id=ADMIN)
    row = await store.asset(uploaded["asset_id"])
    assert row is not None

    report = await a.gc_unreferenced(_StaleSnapshot(store), storage, now=NOW + timedelta(hours=2))

    assert (report.selected, report.deleted_files, report.deleted_rows, report.failed) == (1, 0, 0, ())
    assert storage.exists(row.storage_key) and await store.asset(row.id) is not None


def test_gc_task_is_registered_and_scheduled_hourly() -> None:
    from ddi_ai.workers.branding import GC_TASK_NAME, set_branding_jobs
    from ddi_ai.workers.celery_app import celery_settings, make_celery_app

    app = make_celery_app(eager=True)
    assert GC_TASK_NAME in app.tasks
    for schedule in (app.conf.beat_schedule, celery_settings("redis://localhost:6380/0")["beat_schedule"]):
        [entry] = [e for e in schedule.values() if e["task"] == GC_TASK_NAME]
        assert entry["schedule"] == 3600.0

    class _Jobs:
        async def gc_assets(self) -> dict[str, int]:
            return {"selected": 2, "deleted_files": 2, "deleted_rows": 2, "failed": 0}

    set_branding_jobs(_Jobs())
    try:
        assert app.tasks[GC_TASK_NAME].apply().get() == {
            "selected": 2,
            "deleted_files": 2,
            "deleted_rows": 2,
            "failed": 0,
        }
    finally:
        set_branding_jobs(None)


# ------------------------------------------------------------------ startup checks


def test_create_app_loads_the_default_branding() -> None:
    from ddi_ai.api.main import create_app
    from ddi_ai.config.loader import load_config

    app = create_app(load_config("test", env={}))

    loaded = app.state.default_branding
    assert isinstance(loaded, DefaultBranding)
    assert loaded.logo_rep_color.startswith("#")


def test_missing_font_file_stops_create_app_and_the_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from ddi_ai.api.main import create_app
    from ddi_ai.config.loader import load_config
    from ddi_ai.workers.branding import check_branding_at_worker_start

    manifest = write_test_font_manifest(tmp_path)
    (manifest.parent / "DMSans-VariableFont.ttf").unlink()
    monkeypatch.setattr(fonts, "configured_manifest_path", lambda _config: manifest)

    with pytest.raises(MissingFontError) as missing:
        create_app(load_config("test", env={}))
    assert missing.value.families == ("DM Sans",)
    assert "DM Sans" in caplog.text

    with pytest.raises(SystemExit) as stopped:
        check_branding_at_worker_start(BrandingSection())
    assert stopped.value.code == 1


def test_missing_logo_stops_startup_naming_path_and_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = write_default_branding_tree(tmp_path / "tree")
    tree.image("logo").unlink()
    monkeypatch.setattr(defaults, "configured_paths", lambda _config: (tree.default_file, tree.asset_root))

    with pytest.raises(DefaultBrandingError) as failed:
        check_branding_startup(BrandingSection())

    assert failed.value.field == "logo" and failed.value.reason == "file not found"
    assert failed.value.path == tree.document["fields"]["logo"]["file"]


def test_worker_start_check_passes_on_a_valid_tree() -> None:
    from ddi_ai.workers.branding import check_branding_at_worker_start

    check_branding_at_worker_start(BrandingSection())  # no SystemExit
