"""Signed media URLs (task 6.7; Req 7.6, 7.7, 7.12): signer examples and the media router.

Offline: real HMAC signer, LocalFileStorage under tmp_path, a FastAPI app with
only the media router. The caller hook (get_media_access) is overridden with
real Subjects; decide() runs unmodified.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ddi_ai.access.model import ADMIN, LEARNER, Entitlement, Scope, Subject
from ddi_ai.access.registry import route_table
from ddi_ai.access.signed_urls import (
    LINK_INVALID,
    MediaPathError,
    MediaSigner,
    SignedUrlError,
    SigningKeyMissingError,
    signer_from_config,
)
from ddi_ai.api.deps import get_storage
from ddi_ai.api.routers.media import (
    MediaAccess,
    RangeNotSatisfiableError,
    get_media_access,
    get_media_signer,
    parse_byte_range,
    router,
)
from ddi_ai.config.loader import load_config
from ddi_ai.storage.files import LocalFileStorage

KEY = b"k" * 32
T0 = 1_700_000_000.0
VIDEO = "courses/docker/videos/s01e01.mp4"
VIDEO_BYTES = b"0123456789abcdef"


def signer(ttl: int = 600, key: bytes = KEY) -> MediaSigner:
    return MediaSigner(key, ttl_seconds=ttl)


# ------------------------------------------------------------------ signer


def test_sign_then_verify_round_trip_and_url_shape() -> None:
    signed = signer().sign(VIDEO, "user-1", now=T0)
    assert signed.exp == int(T0) + 600
    parts = urlsplit(signed.url)
    assert parts.path == f"/api/media/f/{VIDEO}"
    query = parse_qs(parts.query)
    assert query == {"u": ["user-1"], "exp": [str(signed.exp)], "sig": [signed.sig]}
    verified = signer().verify(VIDEO, "user-1", str(signed.exp), signed.sig, now=T0 + 1)
    assert verified == signed


@pytest.mark.parametrize("field", ["path", "uid", "exp", "sig"])
def test_changing_any_field_fails_verification(field: str) -> None:
    s = signer()
    signed = s.sign(VIDEO, "user-1", now=T0)
    args = {"path": VIDEO, "uid": "user-1", "exp": str(signed.exp), "sig": signed.sig}
    args[field] = {
        "path": "courses/docker/videos/s01e02.mp4",
        "uid": "user-2",
        "exp": str(signed.exp - 1),
        "sig": ("0" if signed.sig[0] != "0" else "1") + signed.sig[1:],
    }[field]
    with pytest.raises(SignedUrlError) as info:
        s.verify(args["path"], args["uid"], args["exp"], args["sig"], now=T0 + 1)
    assert str(info.value) == LINK_INVALID


def test_url_expires_at_exp() -> None:
    s = signer(ttl=60)
    signed = s.sign(VIDEO, "user-1", now=T0)
    s.verify(VIDEO, "user-1", signed.exp, signed.sig, now=signed.exp - 1)
    with pytest.raises(SignedUrlError) as info:
        s.verify(VIDEO, "user-1", signed.exp, signed.sig, now=signed.exp)
    assert info.value.reason == "expired"


def test_url_living_longer_than_current_ttl_is_refused() -> None:
    long_lived = signer(ttl=3600).sign(VIDEO, "user-1", now=T0)
    with pytest.raises(SignedUrlError) as info:
        signer(ttl=600).verify(VIDEO, "user-1", long_lived.exp, long_lived.sig, now=T0)
    assert info.value.reason == "lifetime_exceeds_ttl"


def test_other_key_fails() -> None:
    signed = signer().sign(VIDEO, "user-1", now=T0)
    with pytest.raises(SignedUrlError):
        signer(key=b"x" * 32).verify(VIDEO, "user-1", signed.exp, signed.sig, now=T0)


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/etc/passwd",
        "../secrets.env",
        "courses/../.env",
        "courses/docker/../../x",
        "courses//docker/a.mp4",
        "courses/./docker/a.mp4",
        "courses\\docker\\a.mp4",
        "courses/docker/.hidden",
        "courses/docker/a.mp4/",
        "C:/Windows/win.ini",
        "courses/docker/a%2e%2e",
        "courses/docker/a|b.mp4",
        "x" * 513,
    ],
)
def test_unsafe_paths_are_never_signed_or_verified(path: str) -> None:
    s = signer()
    with pytest.raises(MediaPathError):
        s.sign(path, "user-1", now=T0)
    good = s.sign(VIDEO, "user-1", now=T0)
    with pytest.raises(SignedUrlError):
        s.verify(path, "user-1", good.exp, good.sig, now=T0)


def test_malformed_inputs_fail_closed() -> None:
    s = signer()
    good = s.sign(VIDEO, "user-1", now=T0)
    for uid, exp, sig in [
        ("", good.exp, good.sig),
        ("user|1", good.exp, good.sig),
        ("user-1", "-5", good.sig),
        ("user-1", "12a", good.sig),
        ("user-1", True, good.sig),
        ("user-1", good.exp, good.sig.upper()),
        ("user-1", good.exp, good.sig[:-1]),
        ("user-1", good.exp, "é" * 64),
    ]:
        with pytest.raises(SignedUrlError):
            s.verify(VIDEO, uid, exp, sig, now=T0)


def test_signer_rejects_weak_key_and_out_of_range_ttl() -> None:
    with pytest.raises(ValueError):
        MediaSigner(b"short", ttl_seconds=600)
    for ttl in (0, 3601):
        with pytest.raises(ValueError):
            MediaSigner(KEY, ttl_seconds=ttl)


def test_signer_from_config_uses_signing_key_and_ttl_minutes() -> None:
    config = load_config(
        "test",
        env={"DDI_SIGNING_KEY": "s" * 32},
        overrides={"access": {"signed_url_ttl_minutes": 5}},
    )
    first, second = signer_from_config(config), signer_from_config(config)
    assert first.ttl_seconds == 300
    signed = first.sign(VIDEO, "user-1", now=T0)
    assert second.verify(VIDEO, "user-1", signed.exp, signed.sig, now=T0 + 299).path == VIDEO
    # Same key as MediaSigner built directly from DDI_SIGNING_KEY.
    direct = MediaSigner(b"s" * 32, ttl_seconds=300)
    assert direct.sign(VIDEO, "user-1", now=T0) == signed


def test_prod_refuses_without_signing_key() -> None:
    prod = SimpleNamespace(
        profile="prod",
        secrets=SimpleNamespace(ddi_signing_key=None),
        access=SimpleNamespace(signed_url_ttl_minutes=10),
    )
    with pytest.raises(SigningKeyMissingError):
        signer_from_config(prod)


# ------------------------------------------------------------------ byte ranges


def test_parse_byte_range_examples() -> None:
    assert parse_byte_range(None, 100) is None
    assert parse_byte_range("bytes=0-9", 100) == (0, 9)
    assert parse_byte_range("bytes=90-", 100) == (90, 99)
    assert parse_byte_range("bytes=-10", 100) == (90, 99)
    assert parse_byte_range("bytes=50-500", 100) == (50, 99)
    assert parse_byte_range("bytes=0-1,5-6", 100) is None  # multi-range: whole file
    assert parse_byte_range("items=0-1", 100) is None
    with pytest.raises(RangeNotSatisfiableError):
        parse_byte_range("bytes=100-", 100)
    with pytest.raises(RangeNotSatisfiableError):
        parse_byte_range("bytes=-0", 100)


# ------------------------------------------------------------------ router


NOW = datetime.now(UTC)


def learner(*entitlements: Entitlement) -> Subject:
    return Subject(user_id="user-1", role=LEARNER, email_verified=True, entitlements=frozenset(entitlements))


ACTIVE = Entitlement(Scope.course("docker"))
EXPIRED = Entitlement(Scope.course("docker"), valid_until=NOW - timedelta(minutes=1))
REVOKED = Entitlement(Scope.course("docker"), status="revoked")
OTHER_COURSE = Entitlement(Scope.course("kubernetes"))
ADMIN_SUBJECT = Subject(user_id="admin-1", role=ADMIN, email_verified=True)


@pytest.fixture
def media(tmp_path):
    storage = LocalFileStorage(tmp_path)
    storage.save(VIDEO, VIDEO_BYTES)
    storage.save("courses/docker/qa/report.json", b"{}")
    app = FastAPI()
    app.include_router(router)
    caller: dict[str, Subject | None] = {"subject": None}
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_media_signer] = lambda: signer()
    app.dependency_overrides[get_media_access] = lambda: MediaAccess(subject=caller["subject"])
    return TestClient(app), caller, app


def test_every_media_route_declares_a_policy(media) -> None:
    _, _, app = media
    entries = [e for e in route_table(app) if e.path.startswith("/api/media")]
    assert {e.path for e in entries} == {"/api/media/sign", "/api/media/f/{path:path}"}
    assert all(e.problem is None for e in entries)


def test_sign_without_subject_is_401(media) -> None:
    client, _, _ = media
    response = client.get("/api/media/sign", params={"path": VIDEO})
    assert response.status_code == 401
    assert response.json() == {"error": "authentication_required"}


@pytest.mark.parametrize("entitlements", [(), (EXPIRED,), (REVOKED,), (OTHER_COURSE,)])
def test_sign_without_active_entitlement_is_402_without_url(media, entitlements) -> None:
    client, caller, _ = media
    caller["subject"] = learner(*entitlements)
    response = client.get("/api/media/sign", params={"path": VIDEO})
    assert response.status_code == 402
    assert response.json() == {"error": "payment_required", "plan": None}


def test_signed_url_streams_the_file_with_range_support(media) -> None:
    client, caller, _ = media
    caller["subject"] = learner(ACTIVE)
    response = client.get("/api/media/sign", params={"path": VIDEO})
    assert response.status_code == 200
    url = response.json()["url"]
    assert response.json()["expires_at"].endswith("Z")

    full = client.get(url)
    assert full.status_code == 200
    assert full.content == VIDEO_BYTES
    assert full.headers["content-type"] == "video/mp4"

    part = client.get(url, headers={"Range": "bytes=2-5"})
    assert part.status_code == 206
    assert part.content == VIDEO_BYTES[2:6]
    assert part.headers["content-range"] == f"bytes 2-5/{len(VIDEO_BYTES)}"


def test_tampered_or_foreign_links_return_no_content(media, tmp_path) -> None:
    client, caller, _ = media
    LocalFileStorage(tmp_path).save("courses/docker/videos/s01e02.mp4", b"other")
    caller["subject"] = learner(ACTIVE)
    url = client.get("/api/media/sign", params={"path": VIDEO}).json()["url"]
    parts = urlsplit(url)
    query = parse_qs(parts.query)

    bad_sig = url.replace(query["sig"][0], "0" * 64)
    other_file = url.replace("s01e01.mp4", "s01e02.mp4")
    other_user = url.replace("u=user-1", "u=user-2")
    traversal = f"/api/media/f/courses/docker/videos/..%2F..%2F..%2Fsecrets?{parts.query}"
    missing = f"/api/media/f/{VIDEO}"
    for candidate in (bad_sig, other_file, other_user, traversal, missing):
        response = client.get(candidate)
        assert response.status_code == 403, candidate
        assert response.json() == {"error": LINK_INVALID}


def test_admin_only_assets_look_missing_to_learners(media) -> None:
    client, caller, _ = media
    caller["subject"] = learner(ACTIVE)
    restricted = client.get("/api/media/sign", params={"path": "courses/docker/qa/report.json"})
    missing = client.get("/api/media/sign", params={"path": "courses/docker/videos/nope.mp4"})
    assert restricted.status_code == missing.status_code == 404
    assert restricted.json() == missing.json() == {"error": "not_found"}

    caller["subject"] = ADMIN_SUBJECT
    assert client.get("/api/media/sign", params={"path": "courses/docker/qa/report.json"}).status_code == 200


@pytest.mark.parametrize("path", ["../.env", "courses/docker/../../.env", "published/x/y.mp4", "courses/Bad_Slug/a.mp4"])
def test_sign_rejects_non_course_paths(media, path: str) -> None:
    client, caller, _ = media
    caller["subject"] = ADMIN_SUBJECT
    response = client.get("/api/media/sign", params={"path": path})
    assert response.status_code == 422
    assert response.json() == {"error": "invalid_media_path"}
