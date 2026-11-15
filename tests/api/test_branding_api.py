"""Branding API (luim task 4.2; design Part D): example tests and Property 9.

The app is the in-memory auth stack plus the branding router (``tests/api/branding_stack.py``):
a real :class:`~ddi_ai.branding.service.BrandingService` over an
:class:`~ddi_ai.branding.store.InMemoryBrandingStore` and a
:class:`~ddi_ai.storage.files.LocalFileStorage` in ``tmp_path``, the real Access_Gate, the
platform body limits (with the Brand_Asset override), CSRF middleware and default deny.

Requirements: 7.10, 7.11, 20.2, 23.2, 23.4, 23.5, 23.11, 24.1-24.8, 24.10, 33.3, 33.4, 33.5, 33.9.
"""

from __future__ import annotations

import io
import string
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from hypothesis import HealthCheck, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402
from PIL import Image  # noqa: E402

from ddi_ai.api.routers.auth import AuthRateLimits  # noqa: E402
from ddi_ai.branding.assets import (  # noqa: E402
    REASON_ANIMATED,
    REASON_CORRUPT,
    REASON_DIMENSIONS,
    REASON_FORMAT,
    REASON_TOO_LARGE,
    REASON_TRAILING,
)
from ddi_ai.branding.resolve import PUBLIC_FIELDS  # noqa: E402
from ddi_ai.branding.service import (  # noqa: E402
    ACTION_ORG_ASSET_UPLOADED,
    ACTION_ORG_CHANGED,
    ACTION_ORG_RESET,
    ACTION_OVERRIDE_ADMIN_RESET,
)
from ddi_ai.branding.text import RULE_CONTROL_CHARS, RULE_PLACEHOLDER, RULE_TOO_SHORT  # noqa: E402
from ddi_ai.branding.validate import RULE_ORG_ONLY_FIELD, RULE_UNKNOWN_FIELD  # noqa: E402
from ddi_ai.security.csrf import CSRF_ERROR_CODE  # noqa: E402
from tests.api.branding_stack import BrandingWorld, build_branding_world  # noqa: E402
from tests.fixtures.branding.images import HAS_WEBP  # noqa: E402
from tests.fixtures.branding.logos import brand_mark, png_bytes, starfield_logo  # noqa: E402

PUBLIC = "/api/branding/public"
EFFECTIVE = "/api/branding/effective"
ME = "/api/me/branding"
ME_RESET = "/api/me/branding/reset"
ME_ASSETS = "/api/me/branding/assets"
ADMIN = "/api/admin/branding"
ADMIN_RESET = "/api/admin/branding/reset"
ADMIN_ASSETS = "/api/admin/branding/assets"
ASSET = "/api/branding/assets/{}"

MB = 1024 * 1024
FORBIDDEN = {"error": "forbidden"}
NOT_FOUND = {"error": "not_found"}
UNSET = {"unset": True}

LOGO_SIZE = (48, 20)
LOGO_PNG = png_bytes(starfield_logo(*LOGO_SIZE, stars=8))
MARK_PNG = png_bytes(brand_mark(16))


# --------------------------------------------------------------------------- #
# Files of Req 33.4
# --------------------------------------------------------------------------- #


def solid_png(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (20, 40, 80)).save(buf, "PNG")
    return buf.getvalue()


def _frames() -> list[Image.Image]:
    return [Image.new("RGB", (8, 8), colour) for colour in ((200, 30, 30), (30, 30, 200), (30, 200, 30))]


def animated_png() -> bytes:
    frames = _frames()
    buf = io.BytesIO()
    frames[0].save(buf, "PNG", save_all=True, append_images=frames[1:], duration=100, loop=0)
    return buf.getvalue()


def animated_webp() -> bytes:
    frames = _frames()
    buf = io.BytesIO()
    frames[0].save(buf, "WEBP", save_all=True, append_images=frames[1:], duration=100, lossless=True)
    return buf.getvalue()


SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><script>alert(1)</script></svg>'
HTML = b"<!doctype html><html><body onload=alert(1)>logo</body></html>"

# (file name, content type, bytes builder, expected 422 reason); the id names the Req 33.4 case.
REJECTED_FILES: list[Any] = [
    pytest.param("logo.svg", "image/svg+xml", lambda w: SVG, REASON_FORMAT, id="svg"),
    pytest.param("logo.png", "image/png", lambda w: SVG, REASON_FORMAT, id="svg-named-png"),
    pytest.param("logo.png", "image/png", lambda w: HTML, REASON_FORMAT, id="html-named-png"),
    pytest.param("logo.png", "image/png", lambda w: b"\x00" * (w.service.max_bytes + 1), REASON_TOO_LARGE,
                 id="over-2MB"),
    pytest.param("wide.png", "image/png", lambda w: solid_png(4097, 1), REASON_DIMENSIONS, id="4097px-wide"),
    pytest.param("tall.png", "image/png", lambda w: solid_png(1, 4097), REASON_DIMENSIONS, id="4097px-tall"),
    pytest.param("anim.png", "image/png", lambda w: animated_png(), REASON_ANIMATED, id="apng"),
    pytest.param(
        "anim.webp", "image/webp", lambda w: animated_webp(), REASON_ANIMATED, id="animated-webp",
        marks=pytest.mark.skipif(not HAS_WEBP, reason="Pillow built without WebP"),
    ),
    pytest.param("cut.png", "image/png", lambda w: LOGO_PNG[: len(LOGO_PNG) // 2], REASON_CORRUPT, id="truncated"),
    # Req 33.9: a polyglot (valid PNG plus a script payload) is rejected and nothing is stored.
    pytest.param("poly.png", "image/png", lambda w: LOGO_PNG + b"<script>alert(1)</script>", REASON_TRAILING,
                 id="polyglot"),
]


# --------------------------------------------------------------------------- #
# Fixtures and helpers
# --------------------------------------------------------------------------- #


@pytest.fixture
def world(default_branding_tree: Any, tmp_path: Any) -> Iterator[BrandingWorld]:
    w = build_branding_world(default_branding_tree, tmp_path / "storage")
    with w.client:
        yield w


def upload(
    world: BrandingWorld,
    level: str,
    role: str,
    data: bytes,
    *,
    caller: str | None = None,
    version: int = 0,
    name: str = "logo.png",
    content_type: str = "image/png",
    headers: dict[str, str] | None = None,
) -> Any:
    base = ADMIN_ASSETS if level == "org" else ME_ASSETS
    who = caller or ("admin" if level == "org" else "ada")
    return world.client.post(
        f"{base}/{role}",
        files={"file": (name, data, content_type)},
        data={"version": str(version)},
        headers=headers if headers is not None else world.bearer(who),
    )


def patch_me(world: BrandingWorld, caller: str, version: int, fields: dict[str, Any]) -> Any:
    return world.client.patch(ME, json={"version": version, "fields": fields}, headers=world.bearer(caller))


def patch_org(world: BrandingWorld, version: int, fields: dict[str, Any], *, caller: str = "admin") -> Any:
    return world.client.patch(ADMIN, json={"version": version, "fields": fields}, headers=world.bearer(caller))


# --------------------------------------------------------------------------- #
# Endpoint shapes and ETag
# --------------------------------------------------------------------------- #


def test_public_branding_has_the_16_fields_and_never_an_override(world: BrandingWorld) -> None:
    first = world.client.get(PUBLIC)
    assert first.status_code == 200, first.text
    fields = first.json()["fields"]
    assert set(fields) == set(PUBLIC_FIELDS) and len(fields) == 16
    assert fields["logo"]["kind"] == "default"
    assert first.headers["cache-control"] == "no-cache"
    etag = first.headers["etag"]
    assert world.client.get(PUBLIC, headers={"If-None-Match": etag}).status_code == 304

    # A user's override never reaches the public endpoint (Req 24.1).
    assert patch_me(world, "ada", 0, {"product_name": "Ada Only"}).status_code == 200
    unchanged = world.client.get(PUBLIC)
    assert unchanged.json()["fields"]["product_name"] == fields["product_name"]
    assert unchanged.headers["etag"] == etag

    # An Org change does, with a new ETag.
    assert patch_org(world, 0, {"product_name": "Acme Learning"}).status_code == 200
    changed = world.client.get(PUBLIC)
    assert changed.json()["fields"]["product_name"] == "Acme Learning"
    assert changed.headers["etag"] != etag
    assert "Ada Only" not in changed.text


def test_effective_branding_shape_sources_and_version_etag(world: BrandingWorld) -> None:
    assert world.client.get(EFFECTIVE).status_code == 401

    r = world.client.get(EFFECTIVE, headers=world.bearer("ada"))
    assert r.status_code == 200, r.text
    assert r.headers["etag"] == '"v0"' and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert {"fields", "override", "locked_fields", "replaced_colour_fields", "version", "default_version"} <= set(body)
    assert body["version"] == 0 and body["override"] == {} and body["locked_fields"] == []
    assert body["default_version"].startswith("sha256:")
    for name, item in body["fields"].items():
        assert set(item) == {"value", "source"}, name
    assert body["fields"]["product_name"]["source"] == "default"

    saved = patch_me(world, "ada", 0, {"product_name": "Ada's Luim"})
    assert saved.status_code == 200, saved.text
    assert saved.headers["etag"] == '"v1"'
    assert saved.json()["version"] == 1
    assert saved.json()["effective"]["fields"]["product_name"] == {"value": "Ada's Luim", "source": "user"}

    again = world.client.get(EFFECTIVE, headers=world.bearer("ada"))
    assert again.headers["etag"] == '"v1"'
    assert again.json()["override"] == {"product_name": "Ada's Luim"}
    # Another user's view is untouched.
    bob = world.client.get(EFFECTIVE, headers=world.bearer("bob")).json()
    assert bob["version"] == 0 and bob["fields"]["product_name"]["source"] == "default"


def test_stale_version_is_409_with_the_current_version_and_nothing_changes(world: BrandingWorld) -> None:
    assert patch_me(world, "ada", 0, {"tagline": "First"}).status_code == 200
    before = world.snapshot()

    stale = patch_me(world, "ada", 0, {"tagline": "Second"})
    assert stale.status_code == 409, stale.text
    assert stale.json()["error"] == "version_conflict" and stale.json()["current_version"] == 1

    stale_org = patch_org(world, 7, {"tagline": "Org"})
    assert stale_org.status_code == 409 and stale_org.json()["current_version"] == 0
    assert world.snapshot() == before


def test_invalid_submission_is_422_naming_every_failing_field(world: BrandingWorld) -> None:
    before = world.snapshot()
    r = patch_me(
        world,
        "ada",
        0,
        {
            "product_name": "",
            "tagline": "bad\u0007text",
            "greeting": "Hi {user}",
            "no_such_field": "x",
            "assistant_name": "Bot",
        },
    )
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["error"] == "invalid_input"
    rules = {item["name"]: item["rule"] for item in body["fields"]}
    assert rules == {
        "product_name": RULE_TOO_SHORT,
        "tagline": RULE_CONTROL_CHARS,
        "greeting": RULE_PLACEHOLDER,
        "no_such_field": RULE_UNKNOWN_FIELD,
        "assistant_name": RULE_ORG_ONLY_FIELD,
    }
    assert world.snapshot() == before


def test_colours_failing_the_contrast_check_are_422_with_the_pair(world: BrandingWorld) -> None:
    background = world.service.default.values()["background"]
    before = world.snapshot()

    r = patch_org(world, 0, {"text": background})
    assert r.status_code == 422, r.text
    pairs = r.json()["pairs"]
    failing = [p for p in pairs if (p["foreground"], p["background"]) == ("text", "background")]
    assert failing == [{"foreground": "text", "background": "background", "ratio": 1.0, "required": 4.5}]
    assert world.snapshot() == before  # nothing saved, no audit entry


def test_admin_reads_changes_and_resets_org_branding_with_audit(world: BrandingWorld) -> None:
    admin_id = world.uid("admin")
    read = world.client.get(ADMIN, headers=world.bearer("admin"))
    assert read.status_code == 200, read.text
    assert read.headers["etag"] == '"v0"'
    body = read.json()
    assert body["version"] == 0 and body["locked_fields"] == []
    assert body["fields"] and all(value == UNSET for value in body["fields"].values())

    saved = patch_org(world, 0, {"product_name": "Acme Learning"})
    assert saved.status_code == 200, saved.text
    assert saved.headers["etag"] == '"v1"'
    assert saved.json()["version"] == 1
    assert saved.json()["org"]["fields"]["product_name"] == {"value": "Acme Learning"}
    [entry] = world.entries(ACTION_ORG_CHANGED)
    assert (entry.outcome, entry.actor_id) == ("success", admin_id)
    assert entry.ts.utcoffset() is not None and entry.ts.utcoffset().total_seconds() == 0
    assert entry.details == {"changes": [{"field": "product_name", "previous": UNSET, "new": "Acme Learning"}]}

    reset = world.client.post(ADMIN_RESET, json={"version": 1}, headers=world.bearer("admin"))
    assert reset.status_code == 200, reset.text
    assert reset.json()["version"] == 2 and reset.headers["etag"] == '"v2"'
    assert all(value == UNSET for value in reset.json()["org"]["fields"].values())
    [reset_entry] = world.entries(ACTION_ORG_RESET)
    assert reset_entry.actor_id == admin_id
    assert reset_entry.details == {"changes": [{"field": "product_name", "previous": "Acme Learning", "new": UNSET}]}


def test_admin_reset_of_a_user_override_is_audited_without_values(world: BrandingWorld) -> None:
    secret = "Ada Private Space"
    assert patch_me(world, "ada", 0, {"product_name": secret, "tagline": "Mine"}).status_code == 200

    r = world.client.delete(f"/api/admin/users/{world.uid('ada')}/branding", headers=world.bearer("admin"))
    assert r.status_code == 204, r.text
    assert r.content == b""
    effective = world.client.get(EFFECTIVE, headers=world.bearer("ada")).json()
    assert effective["override"] == {} and effective["version"] == 2
    assert effective["fields"]["product_name"]["source"] == "default"

    [entry] = world.entries(ACTION_OVERRIDE_ADMIN_RESET)
    assert (entry.outcome, entry.actor_id, entry.target_id) == ("success", world.uid("admin"), world.uid("ada"))
    assert entry.details == {}
    assert secret not in repr(entry) and "Mine" not in repr(entry)

    # The same answer whether or not the target has an override, or an account (Req 24.10).
    targets = [world.uid("bob"), str(uuid.uuid4())]
    for target in targets:
        other = world.client.delete(f"/api/admin/users/{target}/branding", headers=world.bearer("admin"))
        assert (other.status_code, other.content) == (r.status_code, r.content)
    assert [e.target_id for e in world.entries(ACTION_OVERRIDE_ADMIN_RESET)] == [world.uid("ada"), *targets]


def test_branding_writes_without_a_session_are_401_and_change_nothing(world: BrandingWorld) -> None:
    before = world.snapshot()
    c = world.client
    responses = [
        c.patch(ME, json={"version": 0, "fields": {"tagline": "x"}}),
        c.post(ME_RESET, json={"version": 0}),
        c.post(f"{ME_ASSETS}/logo", files={"file": ("logo.png", LOGO_PNG, "image/png")}, data={"version": "0"}),
        c.get(ADMIN),
        c.patch(ADMIN, json={"version": 0, "fields": {"tagline": "x"}}),
        c.post(ADMIN_RESET, json={"version": 0}),
        c.post(f"{ADMIN_ASSETS}/logo", files={"file": ("logo.png", LOGO_PNG, "image/png")}, data={"version": "0"}),
        c.delete(f"/api/admin/users/{world.uid('ada')}/branding"),
    ]
    assert [r.status_code for r in responses] == [401] * len(responses)
    assert all("Luim" not in r.text for r in responses)  # no branding values in a refusal
    assert world.snapshot() == before


def test_without_a_branding_service_the_routes_answer_503(default_branding_tree: Any, tmp_path: Any) -> None:
    w = build_branding_world(default_branding_tree, tmp_path / "storage", with_branding_service=False)
    with w.client:
        responses = [
            w.client.get(PUBLIC),
            w.client.get(EFFECTIVE, headers=w.bearer("ada")),
            patch_me(w, "ada", 0, {"tagline": "x"}),
            w.client.get(ADMIN, headers=w.bearer("admin")),
            w.client.get(ASSET.format(uuid.uuid4())),
        ]
    for r in responses:
        assert r.status_code == 503, r.text
        assert r.json()["error"] == "branding_unavailable"


# --------------------------------------------------------------------------- #
# CSRF and rate limits (Req 24.8, 33.5)
# --------------------------------------------------------------------------- #

CSRF_WRITES: dict[str, str] = {
    "me_patch": "ada",
    "me_reset": "ada",
    "me_asset": "ada",
    "org_patch": "admin",
    "org_reset": "admin",
    "org_asset": "admin",
    "admin_user_reset": "admin",
}


def send_write(world: BrandingWorld, which: str, headers: dict[str, str]) -> Any:
    c = world.client
    if which == "me_patch":
        return c.patch(ME, json={"version": 0, "fields": {"product_name": "Ada"}}, headers=headers)
    if which == "me_reset":
        return c.post(ME_RESET, json={"version": 0}, headers=headers)
    if which == "me_asset":
        return upload(world, "user", "logo", LOGO_PNG, headers=headers)
    if which == "org_patch":
        return c.patch(ADMIN, json={"version": 0, "fields": {"product_name": "Acme"}}, headers=headers)
    if which == "org_reset":
        return c.post(ADMIN_RESET, json={"version": 0}, headers=headers)
    if which == "org_asset":
        return upload(world, "org", "brand_mark", MARK_PNG, headers=headers)
    if which == "admin_user_reset":
        return c.delete(f"/api/admin/users/{world.uid('bob')}/branding", headers=headers)
    raise ValueError(which)


@pytest.mark.parametrize("which", sorted(CSRF_WRITES))
def test_session_cookie_writes_need_the_bound_csrf_token(world: BrandingWorld, which: str) -> None:
    caller = CSRF_WRITES[which]
    before = world.snapshot()
    # No token, a token bound to another user's Session, and a forged token.
    for token in (None, world.csrf_token("cy"), "garbage-token"):
        r = send_write(world, which, world.cookie_headers(caller, token=token))
        assert r.status_code == 403, r.text
        assert r.json()["error"] == CSRF_ERROR_CODE
        assert world.snapshot() == before

    ok = send_write(world, which, world.cookie_headers(caller, token=world.csrf_token(caller)))
    assert ok.status_code in (200, 201, 204), ok.text


def test_branding_writes_are_rate_limited_per_ip_and_endpoint(default_branding_tree: Any, tmp_path: Any) -> None:
    limits = AuthRateLimits(endpoint_per_minute=2, mail_per_hour=20)
    w = build_branding_world(default_branding_tree, tmp_path / "storage", limits=limits)
    with w.client:
        assert patch_me(w, "ada", 0, {"tagline": "one"}).status_code == 200
        assert patch_me(w, "ada", 1, {"tagline": "two"}).status_code == 200
        before = w.snapshot()

        limited = patch_me(w, "ada", 2, {"tagline": "three"})
        assert limited.status_code == 429, limited.text
        assert limited.json()["error"] == "too_many_requests"
        assert int(limited.headers["retry-after"]) >= 1
        assert w.snapshot() == before

        # The limit is per endpoint: the reset endpoint still answers.
        assert w.client.post(ME_RESET, json={"version": 2}, headers=w.bearer("ada")).status_code == 200

        assert patch_org(w, 0, {"tagline": "a"}).status_code == 200
        assert patch_org(w, 1, {"tagline": "b"}).status_code == 200
        org_limited = patch_org(w, 2, {"tagline": "c"})
        assert org_limited.status_code == 429
        assert len(w.entries(ACTION_ORG_CHANGED)) == 2  # no audit entry for the refused write


# --------------------------------------------------------------------------- #
# Brand_Asset uploads (Req 23.2, 23.4, 33.4, 33.9)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("level", ["org", "user"])
@pytest.mark.parametrize(("name", "content_type", "build", "reason"), REJECTED_FILES)
def test_rejected_uploads_are_422_naming_the_check_and_store_nothing(
    world: BrandingWorld, level: str, name: str, content_type: str, build: Any, reason: str
) -> None:
    before = world.snapshot()
    r = upload(world, level, "logo", build(world), name=name, content_type=content_type)
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["error"] == reason and body["message"]
    assert world.snapshot() == before  # no row, no file, same version, no audit entry


def test_upload_size_split_between_422_and_413(world: BrandingWorld) -> None:
    before = world.snapshot()
    cap = world.service.max_bytes

    just_over = upload(world, "user", "logo", b"\x00" * (cap + 1))
    assert just_over.status_code == 422 and just_over.json()["error"] == REASON_TOO_LARGE

    far_over = upload(world, "user", "logo", b"\x00" * (cap + MB))
    assert far_over.status_code == 413 and far_over.json()["error"] == "payload_too_large"

    # Other branding routes keep the 1 MB limit.
    big_json = patch_me(world, "ada", 0, {"tagline": "x" * (MB + 1)})
    assert big_json.status_code == 413
    assert world.snapshot() == before


def test_accepted_uploads_are_served_with_their_type_and_owner_rules(world: BrandingWorld) -> None:
    mine = upload(world, "user", "logo", LOGO_PNG, caller="ada")
    assert mine.status_code == 201, mine.text
    assert mine.headers["etag"] == '"v1"'
    body = mine.json()
    asset_id = body["asset_id"]
    logo = body["effective"]["fields"]["logo"]
    assert logo["source"] == "user"
    assert logo["value"]["kind"] == "asset" and logo["value"]["url"] == ASSET.format(asset_id)
    assert world.entries(ACTION_ORG_ASSET_UPLOADED) == []  # user uploads are not Org changes

    served = world.client.get(ASSET.format(asset_id), headers=world.bearer("ada"))
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/png"
    assert served.headers["x-content-type-options"] == "nosniff"
    assert served.headers["cache-control"].startswith("private")
    assert Image.open(io.BytesIO(served.content)).size == LOGO_SIZE

    missing = world.client.get(ASSET.format(uuid.uuid4()))
    for headers in ({}, world.bearer("bob"), world.bearer("admin")):
        other = world.client.get(ASSET.format(asset_id), headers=headers)
        assert (other.status_code, other.content) == (404, missing.content)
        assert other.json() == NOT_FOUND

    org = upload(world, "org", "brand_mark", MARK_PNG)
    assert org.status_code == 201, org.text
    org_id = org.json()["asset_id"]
    assert org.json()["org"]["fields"]["brand_mark"]["value"]["kind"] == "asset"
    public = world.client.get(ASSET.format(org_id))
    assert public.status_code == 200 and public.headers["content-type"] == "image/png"
    assert public.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert public.headers["x-content-type-options"] == "nosniff"
    [entry] = world.entries(ACTION_ORG_ASSET_UPLOADED)
    assert entry.actor_id == world.uid("admin")
    assert entry.details == {"field": "brand_mark", "previous": UNSET, "new": {"asset_id": org_id}}


# --------------------------------------------------------------------------- #
# Property 9
# --------------------------------------------------------------------------- #

ADMIN_OPERATIONS = ("read", "change", "lock", "reset", "upload", "reset_user")
TARGETS = ("ada", "bob", "unknown")  # with an override, without one, no account
SLOW = [HealthCheck.too_slow]
names = st.text(alphabet=string.ascii_letters + " ", min_size=1, max_size=40).filter(lambda s: s.strip() == s)


def admin_operation(world: BrandingWorld, op: str, caller: str, target: str, role: str, value: str, version: int) -> Any:
    c, h = world.client, world.bearer(caller)
    if op == "read":
        return c.get(ADMIN, headers=h)
    if op == "change":
        return c.patch(ADMIN, json={"version": version, "fields": {"product_name": value}}, headers=h)
    if op == "lock":
        return c.patch(ADMIN, json={"version": version, "fields": {"locked_fields": ["product_name"]}}, headers=h)
    if op == "reset":
        return c.post(ADMIN_RESET, json={"version": version}, headers=h)
    if op == "upload":
        return upload(world, "org", role, MARK_PNG if role != "logo" else LOGO_PNG, version=version, headers=h)
    if op == "reset_user":
        return c.delete(f"/api/admin/users/{target}/branding", headers=h)
    raise ValueError(op)


def seed(world: BrandingWorld) -> dict[str, str]:
    """An Org Logo, Ada's override with her own Logo, and Bob without an override."""
    org = upload(world, "org", "logo", LOGO_PNG)
    assert org.status_code == 201, org.text
    mine = upload(world, "user", "logo", LOGO_PNG, caller="ada")
    assert mine.status_code == 201, mine.text
    assert patch_me(world, "ada", 1, {"product_name": "Ada Private"}).status_code == 200
    return {"org": org.json()["asset_id"], "owned": mine.json()["asset_id"]}


# Feature: luim-rebrand-and-custom-branding, Property 9: Access denials do not depend on the target
def test_property_9_admin_operations_refuse_non_admins_identically(world: BrandingWorld) -> None:
    """Every Admin-only branding operation answers a Learner or Author with the same 403 body,
    whatever the target user, records the refusal and changes nothing.

    **Validates: Requirements 23.5, 23.11, 24.3, 24.4, 24.10, 33.5**
    """
    seed(world)
    org_version = world.snapshot().org.version
    reference = world.client.get(ADMIN, headers=world.bearer("ada"))
    assert reference.status_code == 403 and reference.json() == FORBIDDEN

    @settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
    @given(
        caller=st.sampled_from(("ada", "bob", "author")),
        op=st.sampled_from(ADMIN_OPERATIONS),
        target=st.sampled_from(TARGETS),
        unknown=st.uuids(version=4),
        role=st.sampled_from(("logo", "brand_mark", "hero_art")),
        value=names,
    )
    def check(caller: str, op: str, target: str, unknown: uuid.UUID, role: str, value: str) -> None:
        target_id = str(unknown) if target == "unknown" else world.uid(target)
        before = world.snapshot()
        refusals = len(world.refusals)

        r = admin_operation(world, op, caller, target_id, role, value, org_version)

        assert r.status_code == 403, (op, caller, r.text)
        assert r.content == reference.content
        assert world.snapshot() == before
        recorded = [(x.reason, x.status, x.code, x.user_id) for x in world.refusals[refusals:]]
        assert recorded == [("role", 403, "forbidden", world.uid(caller))]

    check()


REQUESTERS = ("anonymous", "bad_token", "ada", "bob", "author", "admin")
ASSET_KINDS = ("org", "owned", "unknown", "malformed")
malformed_ids = st.text(alphabet=string.ascii_letters + string.digits + "-", min_size=1, max_size=64)


def requester_headers(world: BrandingWorld, requester: str) -> dict[str, str]:
    if requester == "anonymous":
        return {}
    if requester == "bad_token":
        return {"Authorization": "Bearer not-a-valid-token"}
    return world.bearer(requester)


# Feature: luim-rebrand-and-custom-branding, Property 9: Access denials do not depend on the target
def test_property_9_brand_assets_are_served_only_to_their_audience(world: BrandingWorld) -> None:
    """Image bytes are returned iff the asset is an Org asset or the requester owns it; every
    other case, including ids that do not exist, gets the identical 404.

    **Validates: Requirements 23.5, 23.11, 24.3, 24.4, 24.10, 33.5**
    """
    ids = seed(world)
    stored: dict[str, tuple[bytes, str]] = {}
    for kind, asset_id in ids.items():
        row = next(r for r in world.snapshot().asset_rows if r.id == asset_id)
        stored[kind] = (world.storage.read_bytes(row.storage_key), row.content_type)
    missing = world.client.get(ASSET.format(uuid.uuid4()))
    assert missing.status_code == 404 and missing.json() == NOT_FOUND

    @settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
    @given(
        requester=st.sampled_from(REQUESTERS),
        kind=st.sampled_from(ASSET_KINDS),
        unknown=st.uuids(version=4),
        malformed=malformed_ids,
    )
    def check(requester: str, kind: str, unknown: uuid.UUID, malformed: str) -> None:
        asset_id = {"unknown": str(unknown), "malformed": malformed}.get(kind) or ids[kind]
        r = world.client.get(ASSET.format(asset_id), headers=requester_headers(world, requester))
        if kind == "org" or (kind == "owned" and requester == "ada"):
            data, content_type = stored[kind]
            assert r.status_code == 200, (requester, kind, r.text)
            assert r.content == data
            assert r.headers["content-type"] == content_type
            assert r.headers["x-content-type-options"] == "nosniff"
        else:
            assert (r.status_code, r.content) == (404, missing.content), (requester, kind)

    check()
