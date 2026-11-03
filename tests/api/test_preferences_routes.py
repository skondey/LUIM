"""``GET/PUT /api/me/preferences`` (paid-access task 16.15): playback speed per account.

Over the in-memory Auth_Service stack (``tests/api/auth_stack.py``) with an
:class:`~ddi_ai.accounts.preferences.InMemoryPreferenceStore` on
``app.state.preference_store``.

Requirements: 4.1, 4.3, 4.5, 4.6, 4.7.
"""

from __future__ import annotations

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.accounts.preferences import InMemoryPreferenceStore, Preferences  # noqa: E402
from ddi_ai.api.routers.me import PREFERENCE_STORE_STATE_ATTR  # noqa: E402
from tests.api.auth_stack import PASSWORD, AuthStack, build_auth_app, build_auth_stack  # noqa: E402

BASE_URL = "https://testserver"
URL = "/api/me/preferences"
ADA = "ada@example.com"
BOB = "bob@example.com"


class FailingSaveStore(InMemoryPreferenceStore):
    """Reads work; every save fails as a database outage would."""

    async def set_playback_speed(self, user_id: str, speed: float) -> Preferences:
        raise RuntimeError("database unavailable")


@pytest.fixture
def stack() -> AuthStack:
    stack = build_auth_stack()
    stack.add_account(ADA, "student")
    stack.add_account(BOB, "student")
    return stack


@pytest.fixture
def store() -> InMemoryPreferenceStore:
    return InMemoryPreferenceStore()


def make_client(stack: AuthStack, store: object | None) -> TestClient:
    def configure(app) -> None:
        if store is not None:
            setattr(app.state, PREFERENCE_STORE_STATE_ATTR, store)

    return TestClient(build_auth_app(stack, configure=configure), base_url=BASE_URL)


@pytest.fixture
def client(stack: AuthStack, store: InMemoryPreferenceStore):
    with make_client(stack, store) as c:
        yield c


def sign_in(client: TestClient, email: str) -> dict[str, str]:
    r = client.post("/api/auth/sign-in", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    client.cookies.clear()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_anonymous_callers_are_refused(client: TestClient) -> None:
    assert client.get(URL).status_code == 401
    assert client.put(URL, json={"playback_speed": 1.25}).status_code == 401


def test_default_is_1x_and_a_saved_speed_follows_the_account(client: TestClient) -> None:
    ada = sign_in(client, ADA)
    r = client.get(URL, headers=ada)
    assert r.status_code == 200, r.text
    assert r.json() == {"playback_speed": 1.0}

    for speed in (0.75, 1, 1.25):  # each save replaces the earlier one (Req 4.3)
        saved = client.put(URL, json={"playback_speed": speed}, headers=ada)
        assert saved.status_code == 200, saved.text
        assert saved.json() == {"playback_speed": float(speed)}
        assert client.get(URL, headers=ada).json() == {"playback_speed": float(speed)}

    client.put(URL, json={"playback_speed": 0.75}, headers=ada)
    # A new Session (another device, or after sign-out and sign-in) sees the same value (Req 4.3, 4.5).
    other_device = sign_in(client, ADA)
    assert client.get(URL, headers=other_device).json() == {"playback_speed": 0.75}
    # Only the caller's own row: another account still has the default.
    assert client.get(URL, headers=sign_in(client, BOB)).json() == {"playback_speed": 1.0}


@pytest.mark.parametrize(
    "body",
    [
        {"playback_speed": 0.5},
        {"playback_speed": 2},
        {"playback_speed": 1.0001},
        {"playback_speed": "1.25"},
        {"playback_speed": True},
        {"playback_speed": None},
        {},
        {"playback_speed": 1.25, "pace_profile": "slow"},  # Req 4.7: nothing else is settable here
    ],
)
def test_other_values_are_422_and_the_saved_value_is_unchanged(client: TestClient, body: dict) -> None:
    ada = sign_in(client, ADA)
    assert client.put(URL, json={"playback_speed": 1.25}, headers=ada).status_code == 200

    r = client.put(URL, json=body, headers=ada)
    assert r.status_code == 422, r.text
    assert r.json()["error"] == "invalid_input"
    assert client.get(URL, headers=ada).json() == {"playback_speed": 1.25}


def test_out_of_set_number_names_the_allowed_values(client: TestClient) -> None:
    r = client.put(URL, json={"playback_speed": 2}, headers=sign_in(client, ADA))
    assert r.status_code == 422
    body = r.json()
    assert body["fields"] == [{"name": "playback_speed", "rule": "allowed_values"}]
    assert "0.75, 1, 1.25" in body["message"]


def test_unknown_stored_value_reads_as_1x(client: TestClient, stack: AuthStack, store: InMemoryPreferenceStore) -> None:
    store.speeds[str(stack.account(ADA).id)] = 2.0  # e.g. a value from an older player
    assert client.get(URL, headers=sign_in(client, ADA)).json() == {"playback_speed": 1.0}


def test_failed_save_is_503_and_keeps_the_previous_value(stack: AuthStack) -> None:
    store = FailingSaveStore()
    store.speeds[str(stack.account(ADA).id)] = 0.75
    with make_client(stack, store) as client:
        ada = sign_in(client, ADA)
        r = client.put(URL, json={"playback_speed": 1.25}, headers=ada)
        assert r.status_code == 503
        assert r.json()["error"] == "service_unavailable"
        assert "database" not in r.text
        assert client.get(URL, headers=ada).json() == {"playback_speed": 0.75}


def test_no_store_configured_is_503(stack: AuthStack) -> None:
    with make_client(stack, None) as client:
        ada = sign_in(client, ADA)
        assert client.get(URL, headers=ada).status_code == 503
        assert client.put(URL, json={"playback_speed": 1}, headers=ada).status_code == 503
