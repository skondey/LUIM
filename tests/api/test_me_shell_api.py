"""``GET /api/me/shell`` and ``PUT /api/me/display-name`` (luim task 4.2; design Part D).

Over the app of ``tests/api/branding_stack.py``: the in-memory auth stack, an
:class:`~ddi_ai.accounts.display_name.InMemoryDisplayNameStore` on
``app.state.display_name_store``, the branding service, the test config (with a chosen
``app.environment``) and an :class:`~ddi_ai.orchestrator.state_manager.InMemoryStateManager`
in place of ``deps.get_state_manager``.

Requirements: 6.7, 7.10, 7.11, 8.3, 8.5, 20.2, 20.3, 20.8.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from ddi_ai.access.model import LEARNER  # noqa: E402
from ddi_ai.accounts.display_name import RULE_CONTROL_CHARS, RULE_TOO_LONG, RULE_TOO_SHORT  # noqa: E402
from ddi_ai.api.routers.me import ADMIN_NAV_ITEMS, STUDIO_NAV_ITEMS  # noqa: E402
from ddi_ai.models.run import GenerationRun  # noqa: E402
from ddi_ai.security.csrf import CSRF_ERROR_CODE  # noqa: E402
from tests.api.branding_stack import BrandingWorld, build_branding_world  # noqa: E402

SHELL = "/api/me/shell"
DISPLAY_NAME = "/api/me/display-name"
STUDIO_IDS = [item_id for item_id, _ in STUDIO_NAV_ITEMS]
ADMIN_IDS = [item_id for item_id, _ in ADMIN_NAV_ITEMS]
T0 = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)


@pytest.fixture
def world(default_branding_tree: Any, tmp_path: Any) -> Iterator[BrandingWorld]:
    w = build_branding_world(default_branding_tree, tmp_path / "storage")
    with w.client:
        yield w


def shell(world: BrandingWorld, name: str) -> Any:
    r = world.client.get(SHELL, headers=world.bearer(name))
    assert r.status_code == 200, r.text
    return r


def put_name(world: BrandingWorld, name: str, value: Any) -> Any:
    return world.client.put(DISPLAY_NAME, json={"display_name": value}, headers=world.bearer(name))


def add_run(world: BrandingWorld, owner: str | None, created_at: datetime) -> str:
    params: dict[str, Any] = {} if owner is None else {"owner_id": owner}
    run = GenerationRun(
        id=uuid.uuid4(), program_name="Docker", params=params, created_at=created_at, updated_at=created_at
    )
    world.state_manager.save(run, {})
    return str(run.id)


# --------------------------------------------------------------------------- #
# GET /api/me/shell
# --------------------------------------------------------------------------- #


def test_shell_needs_sign_in(world: BrandingWorld) -> None:
    assert world.client.get(SHELL).status_code == 401
    assert world.client.put(DISPLAY_NAME, json={"display_name": "Ada"}).status_code == 401


def test_learner_shell_uses_the_email_local_part_and_stores_nothing(world: BrandingWorld) -> None:
    add_run(world, world.uid("ada"), T0)  # a Learner has no Runs item, so no run id either
    r = shell(world, "ada")
    assert r.headers["cache-control"] == "no-store"
    environment = world.config.app.environment
    assert r.json() == {
        "display_name": "ada",
        "display_name_stored": False,
        "environment": None if environment == "production" else environment,
        "nav": {"allowed": []},
        "latest_run_id": None,
    }
    assert world.stack.accounts.display_names.get(world.users["ada"]) is None  # Req 20.3: not stored


def test_long_email_local_part_is_truncated_to_80_code_points(world: BrandingWorld) -> None:
    local = "x" * 90
    uid = world.stack.add_account(f"{local}@example.com", LEARNER)
    pair = asyncio.run(world.stack.sessions.create(uid))
    r = world.client.get(SHELL, headers={"Authorization": f"Bearer {pair.access_token}"})
    assert r.status_code == 200, r.text
    assert r.json()["display_name"] == "x" * 80
    assert r.json()["display_name_stored"] is False


@pytest.mark.parametrize(
    ("environment", "badge"),
    [
        ("production", None),
        ("staging", "staging"),
        ("Production", "Production"),  # exact, case-sensitive match only (Req 7.10, 7.11)
        ("production-eu", "production-eu"),
        ("development", "development"),
    ],
)
def test_environment_badge_is_null_only_for_production(
    default_branding_tree: Any, tmp_path: Any, environment: str, badge: str | None
) -> None:
    w = build_branding_world(default_branding_tree, tmp_path / "storage", environment=environment)
    with w.client:
        assert shell(w, "ada").json()["environment"] == badge


def test_author_shell_lists_studio_items_and_the_newest_own_run(world: BrandingWorld) -> None:
    author = world.uid("author")
    add_run(world, author, T0)
    newest = add_run(world, author, T0 + timedelta(hours=2))
    add_run(world, world.uid("bob"), T0 + timedelta(hours=5))  # someone else's newer run
    add_run(world, None, T0 + timedelta(hours=6))  # a run without an owner

    body = shell(world, "author").json()
    assert body["nav"] == {"allowed": STUDIO_IDS}
    assert body["latest_run_id"] == newest


def test_admin_shell_lists_studio_and_admin_items(world: BrandingWorld) -> None:
    body = shell(world, "admin").json()
    assert body["nav"] == {"allowed": STUDIO_IDS + ADMIN_IDS}
    assert body["latest_run_id"] is None


def test_shell_without_a_working_display_name_store_is_503(default_branding_tree: Any, tmp_path: Any) -> None:
    w = build_branding_world(default_branding_tree, tmp_path / "storage", with_display_name_store=False)
    with w.client:
        r = w.client.get(SHELL, headers=w.bearer("ada"))
        assert r.status_code == 503 and r.json()["error"] == "profile_data_unavailable"
        assert put_name(w, "ada", "Ada").status_code == 503


# --------------------------------------------------------------------------- #
# PUT /api/me/display-name
# --------------------------------------------------------------------------- #


def test_display_name_is_trimmed_stored_encrypted_and_shown(world: BrandingWorld) -> None:
    r = put_name(world, "ada", "  Ada Lovelace \t")
    assert r.status_code == 200, r.text
    assert r.json() == {"display_name": "Ada Lovelace"}
    assert r.headers["cache-control"] == "no-store"

    body = shell(world, "ada").json()
    assert (body["display_name"], body["display_name_stored"]) == ("Ada Lovelace", True)
    stored = world.stack.accounts.display_names[world.users["ada"]]
    assert isinstance(stored, bytes) and b"Ada Lovelace" not in stored  # users.display_name_ct
    # Only the caller's own row changes.
    assert shell(world, "bob").json()["display_name_stored"] is False


@pytest.mark.parametrize(
    ("raw", "saved"),
    [
        ("Cafe\u0301", "Caf\u00e9"),  # NFC
        ("a" * 80, "a" * 80),  # the upper bound
        ("a" * 79 + "e\u0301", "a" * 79 + "\u00e9"),  # 81 code points before NFC, 80 after
        ("\u00c5sa \U0001f680", "\u00c5sa \U0001f680"),  # astral characters count as one each
    ],
)
def test_display_name_length_counts_code_points_after_nfc(world: BrandingWorld, raw: str, saved: str) -> None:
    r = put_name(world, "ada", raw)
    assert r.status_code == 200, r.text
    assert r.json() == {"display_name": saved}
    assert shell(world, "ada").json()["display_name"] == saved


@pytest.mark.parametrize(
    ("raw", "rule"),
    [
        ("", RULE_TOO_SHORT),
        ("   \t ", RULE_TOO_SHORT),
        ("a" * 81, RULE_TOO_LONG),
        ("Ada\u0007", RULE_CONTROL_CHARS),
        ("Ada\nLovelace", RULE_CONTROL_CHARS),
        ("Ada\u0085Lovelace", RULE_CONTROL_CHARS),  # C1 control (U+007F-U+009F)
        ("Ada\u007fLovelace", RULE_CONTROL_CHARS),
    ],
)
def test_invalid_display_names_are_422_and_keep_the_stored_name(world: BrandingWorld, raw: str, rule: str) -> None:
    assert put_name(world, "ada", "Grace").status_code == 200

    r = put_name(world, "ada", raw)
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["error"] == "invalid_input"
    assert body["fields"] == [{"name": "display_name", "rule": rule}]
    assert raw.strip() == "" or raw not in r.text  # the submitted value is never echoed
    assert shell(world, "ada").json()["display_name"] == "Grace"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"display_name": 5},
        {"display_name": None},
        {"display_name": "Ada", "role": "admin"},  # StrictModel: nothing else is settable
        {"display_name": "a" * 401},  # over the request bound
    ],
)
def test_malformed_display_name_bodies_are_422(world: BrandingWorld, body: dict[str, Any]) -> None:
    assert put_name(world, "ada", "Grace").status_code == 200
    r = world.client.put(DISPLAY_NAME, json=body, headers=world.bearer("ada"))
    assert r.status_code == 422, r.text
    assert r.json()["error"] == "invalid_input"
    assert shell(world, "ada").json()["display_name"] == "Grace"


def test_failed_save_is_503_and_keeps_the_previous_name(world: BrandingWorld) -> None:
    assert put_name(world, "ada", "Grace").status_code == 200
    world.display_names.fail = True
    r = put_name(world, "ada", "Hopper")
    assert r.status_code == 503 and r.json()["error"] == "profile_data_unavailable"
    assert world.client.get(SHELL, headers=world.bearer("ada")).status_code == 503
    world.display_names.fail = False
    assert shell(world, "ada").json()["display_name"] == "Grace"


def test_display_name_write_with_a_session_cookie_needs_the_csrf_token(world: BrandingWorld) -> None:
    for token in (None, world.csrf_token("bob"), "garbage-token"):
        r = world.client.put(
            DISPLAY_NAME, json={"display_name": "Forged"}, headers=world.cookie_headers("ada", token=token)
        )
        assert r.status_code == 403 and r.json()["error"] == CSRF_ERROR_CODE
    assert shell(world, "ada").json()["display_name_stored"] is False

    ok = world.client.put(
        DISPLAY_NAME, json={"display_name": "Ada"}, headers=world.cookie_headers("ada", token=world.csrf_token("ada"))
    )
    assert ok.status_code == 200, ok.text
    assert shell(world, "ada").json()["display_name"] == "Ada"
