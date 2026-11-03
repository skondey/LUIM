"""E2E: operator-promoted Admin -> generate (plan) -> read run, through the production app (task 32.3).

Sign-up / sign-in / cookie refresh over the Auth_Service routes are covered by
``tests/api/test_auth_routes.py`` (self sign-up only ever creates a Learner; the
first Admin comes from the bootstrap command, Req 5.2, 5.3).

Uses :func:`ddi_ai.api.app.build_app` (edge middleware, error envelope, CSRF and
default-deny included) with the test config and FastAPI's TestClient, so no
uvicorn is needed. Stores are in-memory; the Access_Gate is the test Gate of
``tests/unit/api_helpers.py`` (reads the role from the in-memory user store) and
the run launcher is the offline fake (placeholder orchestrator executed inline:
no LLM, no network, no Redis).
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")

from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.api.app import build_app  # noqa: E402
from ddi_ai.api.auth import InMemoryUserStore  # noqa: E402
from ddi_ai.api.deps import (  # noqa: E402
    VoiceRepos,
    get_repos,
    get_run_launcher,
    get_state_manager,
    get_storage,
    get_user_store,
)
from ddi_ai.api.routers.auth import get_password_hasher  # noqa: E402
from ddi_ai.orchestrator.state_manager import InMemoryStateManager  # noqa: E402
from ddi_ai.storage.files import LocalFileStorage  # noqa: E402
from ddi_ai.storage.voice_stores import FileConsentStore, InMemoryVoiceProfileStore  # noqa: E402
from tests.unit.api_helpers import PASSWORD, FakeLauncher, env_gate, fast_hasher, make_config  # noqa: E402

EMAIL = "admin@example.com"


@pytest.fixture
def users() -> InMemoryUserStore:
    return InMemoryUserStore()


@pytest.fixture
def client(tmp_path, users: InMemoryUserStore):
    config = make_config()
    state = InMemoryStateManager()
    hasher = fast_hasher()
    launcher = FakeLauncher(config, state)
    storage = LocalFileStorage(tmp_path / "storage")
    repos = VoiceRepos(consents=FileConsentStore(storage), profiles=InMemoryVoiceProfileStore())

    app = build_app(config, environ={}, readiness_checks=[])
    # Course and run routes enforce their Policy through the Access_Gate (task 7.17).
    app.state.access_gate = env_gate(app.state.tokens, users)
    app.dependency_overrides[get_user_store] = lambda: users
    app.dependency_overrides[get_password_hasher] = lambda: hasher
    app.dependency_overrides[get_state_manager] = lambda: state
    app.dependency_overrides[get_run_launcher] = lambda: launcher
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_repos] = lambda: repos
    with TestClient(app) as c:
        yield c


def test_register_login_generate_plan_and_read_run(client: TestClient, users: InMemoryUserStore) -> None:
    # Replaced behaviour: the first account no longer becomes an Admin. A new account is a
    # Learner, and the Gate reads the role from the account row, not from the token claim.
    record = asyncio.run(users.create(EMAIL, fast_hasher().hash(PASSWORD), "student"))
    token = client.app.state.tokens.issue(record.id, "admin", "access")
    headers = {"Authorization": f"Bearer {token}"}
    body = {"program": "Git", "mode": "plan"}
    r = client.post("/api/courses/generate", json=body, headers=headers)
    assert r.status_code == 403 and r.json() == {"error": "forbidden"}, r.text

    # Course generation needs an Author or Admin: promote directly in the store, as an operator would.
    users.users[record.id] = replace(users.users[record.id], role="admin")
    r = client.post("/api/courses/generate", json=body, headers=headers)
    assert r.status_code == 202, r.text
    run_id = r.json()["run_id"]

    r = client.get(f"/api/runs/{run_id}", headers=headers)
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["program_name"] == "Git" and run["mode"] == "plan-only"
    assert run["status"] == "completed"
    assert r.headers.get("X-Request-ID")  # edge middleware from build_app is active
