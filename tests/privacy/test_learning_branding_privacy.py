"""Task 5.4: data export and account deletion cover learning records and branding (Req 15.9, 17.8, 24.12).

* The export archive gets ``learning.json`` (completions with times, events, completion dates,
  Saved_List, Weekly_Goal and the decrypted Milestone_Text) and ``branding.json`` (the stored
  override and the user's Brand_Asset rows) plus the Brand_Asset files under ``brand_assets/``,
  and nothing of another user.
* Every table holding ``learning_records``, ``branding_overrides`` or ``user_brand_assets``
  columns is in the export and deletion registries, and both SQL implementations name it.
  The SQL behaviour itself is checked against PostgreSQL by task 5.8's integration tests.
"""

from __future__ import annotations

import inspect
import io
import json
import uuid
import zipfile
from datetime import UTC, date, datetime

from ddi_ai.db import tables as _tables  # noqa: F401 - registers every table on Base.metadata
from ddi_ai.db.base import Base
from ddi_ai.learning.service import milestone_aad
from ddi_ai.privacy.deletion import BRANDING_AND_LEARNING_TABLES, SqlAccountData, is_brand_asset_key
from ddi_ai.privacy.export import (
    ARCHIVE_FILES,
    BRANDING_EXPORT_TABLES,
    ENVELOPE_CATEGORIES,
    LEARNING_EXPORT_TABLES,
    ExportService,
    InlineExportQueue,
    InMemoryExportDataSource,
    InMemoryExportRequestStore,
    SqlExportDataSource,
)
from ddi_ai.security.audit import InMemoryAuditStore
from ddi_ai.security.crypto import Envelope, aad
from ddi_ai.security.egress import BRANDING_OVERRIDES, LEARNING_RECORDS, USER_BRAND_ASSETS
from ddi_ai.storage.files import LocalFileStorage

KEK = "privacy-learning-kek-" + "k" * 32
T0 = datetime(2027, 1, 18, 9, 0, tzinfo=UTC)
PNG = b"\x89PNG\r\n\x1a\n" + b"alice-logo-pixels"
NEW_CATEGORIES = {LEARNING_RECORDS, BRANDING_OVERRIDES, USER_BRAND_ASSETS}


def make_envelope() -> Envelope:
    envelope = Envelope(KEK)
    for category in ENVELOPE_CATEGORIES:
        envelope.create_data_key(category)
    return envelope


def seed(data: InMemoryExportDataSource, storage: LocalFileStorage, env: Envelope, tag: str) -> tuple[uuid.UUID, str]:
    """One user with a row in every learning and branding table; ``tag`` marks their content."""
    uid = uuid.uuid4()
    data.users[uid] = {
        "id": uid,
        "email_ct": env.encrypt("email", f"{tag}@example.com", aad("users", "email_ct", uid)),
        "role": "student",
        "created_at": T0,
    }
    slug = f"{tag}-course"
    data.lesson_completions.append({"user_id": uid, "course_slug": slug, "lesson_id": "s01e01", "completed_at": T0})
    data.learning_events.append(
        {"id": len(data.learning_events) + 1, "user_id": uid, "kind": "lesson_completed", "course_slug": slug,
         "lesson_id": "s01e01", "season": 1, "occurred_at": T0}
    )
    data.course_completions.append(
        {"user_id": uid, "course_slug": slug, "completed_on": date(2027, 1, 18), "recorded_at": T0}
    )
    data.saved_courses.append({"user_id": uid, "course_slug": f"{tag}-saved", "saved_at": T0})
    data.learner_goals.append(
        {"user_id": uid, "weekly_goal": 3, "updated_at": T0,
         "milestone_text_ct": env.encrypt("profile", f"{tag} milestone", milestone_aad(uid))}
    )
    data.branding_overrides.append(
        {"user_id": uid, "values": {"tagline": f"{tag} tagline"}, "version": 2, "updated_at": T0}
    )
    asset_id = str(uuid.uuid4())
    key = f"branding/assets/{asset_id}.png"
    storage.save(key, PNG if tag == "alice" else b"\x89PNG\r\n\x1a\n" + tag.encode())
    data.brand_assets.append(
        {"id": asset_id, "owner_kind": "user", "owner_user_id": uid, "role": "logo", "format": "png",
         "width": 1, "height": 1, "byte_size": len(PNG), "sha256": "a" * 64, "rep_color": "#112233",
         "opaque": True, "storage_key": key, "created_at": T0, "uploaded_by": uid}
    )
    return uid, asset_id


def unzip(content: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def build_service(tmp_path) -> tuple[ExportService, InMemoryExportDataSource, LocalFileStorage, Envelope]:
    env = make_envelope()
    audit = InMemoryAuditStore()
    data = InMemoryExportDataSource(audit=audit)
    storage = LocalFileStorage(tmp_path)
    queue = InlineExportQueue()
    service = ExportService(
        InMemoryExportRequestStore(), data, storage, env, audit=audit.append, queue=queue, inventory={},
        clock=lambda: T0,
    )
    queue.service = service
    return service, data, storage, env


async def test_export_contains_learning_records_branding_and_asset_files(tmp_path) -> None:
    service, data, storage, env = build_service(tmp_path)
    alice, alice_asset = seed(data, storage, env, "alice")
    _bob, bob_asset = seed(data, storage, env, "bobsecret")
    # An Org Brand_Asset is not personal data and is never exported.
    org_asset = str(uuid.uuid4())
    data.brand_assets.append({"id": org_asset, "owner_kind": "org", "owner_user_id": None,
                              "storage_key": f"branding/assets/{org_asset}.png", "uploaded_by": alice})

    request = await service.request(alice)
    files = unzip((await service.download(request.id, alice)).content)
    assert {"learning.json", "branding.json"} <= set(files) and {"learning.json", "branding.json"} <= set(ARCHIVE_FILES)

    learning = json.loads(files["learning.json"])
    assert learning == {
        "lesson_completions": [{"course_slug": "alice-course", "lesson_id": "s01e01", "completed_at": T0.isoformat()}],
        "learning_events": [
            {"id": 1, "kind": "lesson_completed", "course_slug": "alice-course", "lesson_id": "s01e01",
             "season": 1, "occurred_at": T0.isoformat()}
        ],
        "course_completions": [{"course_slug": "alice-course", "completed_on": "2027-01-18",
                                "recorded_at": T0.isoformat()}],
        "saved_courses": [{"course_slug": "alice-saved", "saved_at": T0.isoformat()}],
        "goals": {"weekly_goal": 3, "milestone_text": "alice milestone", "updated_at": T0.isoformat()},
    }

    branding = json.loads(files["branding.json"])
    assert branding["override"] == {"values": {"tagline": "alice tagline"}, "version": 2, "updated_at": T0.isoformat()}
    [asset] = branding["assets"]
    assert asset["id"] == alice_asset and asset["included"] is True
    assert asset["file"] == f"brand_assets/{alice_asset}.png" and "storage_key" not in asset
    assert files[f"brand_assets/{alice_asset}.png"] == PNG

    manifest = json.loads(files["manifest.json"])
    assert manifest["brand_asset_files"] == [f"brand_assets/{alice_asset}.png"]
    assert manifest["unavailable_fields"] == 0
    categories = {c["id"]: c["files"] for c in json.loads(files["categories.json"])}
    assert "learning.json" in categories[LEARNING_RECORDS]
    assert {"branding.json", "brand_assets/"} <= set(categories[USER_BRAND_ASSETS])
    assert "branding.json" in categories[BRANDING_OVERRIDES]

    blob = b"\n".join(files.values())
    for forbidden in (b"bobsecret", bob_asset.encode(), org_asset.encode()):
        assert forbidden not in blob

    stored = (tmp_path / request.file_key).read_bytes()  # encrypted at rest
    assert b"alice milestone" not in stored and PNG not in stored


async def test_missing_asset_file_is_listed_and_counted(tmp_path) -> None:
    service, data, storage, env = build_service(tmp_path)
    alice, asset_id = seed(data, storage, env, "alice")
    storage.delete(f"branding/assets/{asset_id}.png")
    request = await service.request(alice)
    files = unzip((await service.download(request.id, alice)).content)
    [asset] = json.loads(files["branding.json"])["assets"]
    assert asset["included"] is False
    assert json.loads(files["manifest.json"])["unavailable_fields"] == 1
    assert not any(name.startswith("brand_assets/") for name in files)


async def test_milestone_text_of_another_user_does_not_decrypt(tmp_path) -> None:
    service, data, storage, env = build_service(tmp_path)
    alice, _ = seed(data, storage, env, "alice")
    bob, _ = seed(data, storage, env, "bob")
    alice_goal = next(g for g in data.learner_goals if g["user_id"] == alice)
    bob_goal = next(g for g in data.learner_goals if g["user_id"] == bob)
    alice_goal["milestone_text_ct"] = bob_goal["milestone_text_ct"]  # copied ciphertext (AAD names bob)
    request = await service.request(alice)
    files = unzip((await service.download(request.id, alice)).content)
    assert json.loads(files["learning.json"])["goals"]["milestone_text"] is None
    assert json.loads(files["manifest.json"])["unavailable_fields"] == 1


def _marked_tables() -> dict[str, str]:
    """``table name -> mapped class name`` of tables with a learning or branding PII column."""
    classes = {m.local_table.name: m.class_.__name__ for m in Base.registry.mappers}
    return {
        table.name: classes[table.name]
        for table in Base.metadata.tables.values()
        if any((column.info or {}).get("pii") in NEW_CATEGORIES for column in table.columns)
    }


def test_registries_cover_every_learning_and_branding_table() -> None:
    marked = _marked_tables()
    assert set(marked) == set(BRANDING_AND_LEARNING_TABLES)
    assert set(marked) == set(LEARNING_EXPORT_TABLES) | set(BRANDING_EXPORT_TABLES)
    # design Part E "Privacy": all seven tables of migration 0012, plus practice_exam_runs (0013).
    assert len(BRANDING_AND_LEARNING_TABLES) == 8

    delete_source = inspect.getsource(SqlAccountData.delete_rows)
    export_source = inspect.getsource(SqlExportDataSource.collect)
    for name, cls in marked.items():
        assert f"t.{cls}.__table__" in delete_source, name
        assert f'"{name}"' in delete_source, name  # the count key in the audit entry
        assert f"tb.{cls}.__table__" in export_source, name
    assert "BrandAsset" in inspect.getsource(SqlAccountData.media)  # the files go in delete_media


def test_brand_asset_key_rule() -> None:
    asset_id = str(uuid.uuid4())
    for ext in ("png", "jpg", "jpeg", "webp"):
        assert is_brand_asset_key(f"branding/assets/{asset_id}.{ext}")
    for key in (
        f"branding/assets/{asset_id}.svg",
        f"branding/assets/../{asset_id}.png",
        f"courses/x/{asset_id}.png",
        "branding/assets/not-a-uuid.png",
        None,
    ):
        assert not is_brand_asset_key(key)
