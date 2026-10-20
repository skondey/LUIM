"""Access_Gate dependency: Subject loading, revocation and ownership (task 6.5).

Req 10.7, 12.1, 12.2, 18.5, 18.9, 18.12. Offline: a tiny FastAPI app behind
``DefaultDenyMiddleware``, a fake token verifier (stands in for the JWT keyring
of task 7.5), a fake account store and the in-memory revocation cache.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from ddi_ai.access.gate import (
    AccessClaims,
    AccessDenied,
    AccountState,
    Gate,
    InMemoryRevocationCache,
    RedisRevocationCache,
    RevocationCacheError,
    SessionState,
    TokenInvalid,
    access_denied_handler,
    owner_by_path_param,
    require,
)
from ddi_ai.access.middleware import AccessRefusal, DefaultDenyMiddleware
from ddi_ai.access.model import ADMIN, LEARNER, Policy, Subject
from ddi_ai.access.registry import PUBLIC, check_route_policies, route_table

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SECRET = "protected-content-91c2"
LEARNER_ID = "11111111-1111-4111-8111-111111111111"
OTHER_ID = "22222222-2222-4222-8222-222222222222"
ADMIN_ID = "33333333-3333-4333-8333-333333333333"

SIGNED_IN = Policy()
ADMIN_ONLY = Policy(roles=frozenset({ADMIN}))


# ------------------------------------------------------------------ fakes


class FakeVerifier:
    """Token string -> claims; anything else is invalid (expired, forged, malformed)."""

    def __init__(self) -> None:
        self.tokens: dict[str, AccessClaims] = {}

    def verify_access(self, token: str) -> AccessClaims:
        try:
            return self.tokens[token]
        except KeyError:
            raise TokenInvalid("invalid token") from None


class FakeAccounts:
    def __init__(self) -> None:
        self.accounts: dict[str, AccountState] = {}
        self.sessions: dict[str, SessionState] = {}
        self.down = False
        self.sessions_down = False
        self.session_reads = 0

    async def account(self, user_id: str) -> AccountState | None:
        if self.down:
            raise ConnectionError("db down")
        return self.accounts.get(user_id)

    async def session(self, session_id: str) -> SessionState | None:
        if self.down or self.sessions_down:
            raise ConnectionError("db down")
        self.session_reads += 1
        return self.sessions.get(session_id)


class FakeRedis:
    def __init__(self, values: list[Any] | None = None, error: Exception | None = None) -> None:
        self.values = values or [None, None]
        self.error = error
        self.set_calls: list[tuple[str, Any, dict[str, Any]]] = []

    def mget(self, keys: list[str]) -> list[Any]:
        if self.error is not None:
            raise self.error
        self.keys = keys
        return self.values

    def set(self, key: str, value: Any, **kwargs: Any) -> bool:
        self.set_calls.append((key, value, kwargs))
        return True


@dataclass
class World:
    verifier: FakeVerifier
    accounts: FakeAccounts
    cache: InMemoryRevocationCache
    client: TestClient
    audits: list[AccessRefusal]
    lookups: list[str] = field(default_factory=list)

    def sign_in(
        self, user_id: str, role: Any = LEARNER, *, token_epoch: int = 0, warm: bool = True, **account: Any
    ) -> str:
        sid = f"sid-{user_id[:4]}-{len(self.verifier.tokens)}"
        token = f"tok-{sid}"
        self.verifier.tokens[token] = AccessClaims(user_id=user_id, session_id=sid, epoch=token_epoch, kid="env-1")
        defaults: dict[str, Any] = {"email_verified": True, "mfa_enabled": True}
        defaults.update(account)
        self.accounts.accounts.setdefault(user_id, AccountState(user_id=user_id, role=role, **defaults))
        self.accounts.sessions[sid] = SessionState(sid, user_id, absolute_expires_at=NOW + timedelta(days=7))
        if warm:
            self.cache.epochs.setdefault(user_id, self.accounts.accounts[user_id].security_epoch)
        return token

    def get(self, path: str, token: str | None = None, **kwargs: Any) -> Any:
        headers = dict(kwargs.pop("headers", {}))
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        return self.client.get(path, headers=headers, **kwargs)


def build_app(gate: Gate | None, audits: list[AccessRefusal], lookups: list[str]) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)  # docs routes carry no policy
    app.add_exception_handler(AccessDenied, access_denied_handler)
    app.add_middleware(DefaultDenyMiddleware, audit=audits.append, clock=lambda: NOW)
    if gate is not None:
        app.state.access_gate = gate

    courses = {"c-own": LEARNER_ID, "c-other": OTHER_ID}

    def lookup(course_id: str) -> str | None:
        lookups.append(course_id)
        if course_id == "bad-uuid":
            raise ValueError("malformed id")
        return courses.get(course_id)

    owned = Policy(owner=owner_by_path_param("course_id", lookup))

    @app.get("/public")
    async def public(subject: Subject = Depends(require(PUBLIC))) -> dict[str, Any]:
        return {"user": subject.user_id}

    @app.get("/me")
    async def me(subject: Subject = Depends(require(SIGNED_IN))) -> dict[str, Any]:
        return {"user": subject.user_id, "role": subject.role}

    @app.get("/admin")
    async def admin(subject: Subject = Depends(require(ADMIN_ONLY))) -> dict[str, Any]:
        return {"secret": SECRET}

    @app.get("/courses/{course_id}")
    async def course(course_id: str, subject: Subject = Depends(require(owned))) -> dict[str, Any]:
        return {"course": course_id, "secret": SECRET}

    return app


@pytest.fixture
def world() -> World:
    verifier, accounts, cache = FakeVerifier(), FakeAccounts(), InMemoryRevocationCache()
    audits: list[AccessRefusal] = []
    lookups: list[str] = []
    gate = Gate(verifier=verifier, accounts=accounts, cache=cache, clock=lambda: NOW)
    client = TestClient(build_app(gate, audits, lookups))
    return World(verifier, accounts, cache, client, audits, lookups)


# ------------------------------------------------------------------ registry


def test_require_is_recognised_by_the_registry(world: World) -> None:
    app = world.client.app
    assert check_route_policies(app) == []
    policies = {entry.path: entry.policy for entry in route_table(app)}
    assert policies["/admin"] is ADMIN_ONLY
    assert policies["/public"] is PUBLIC


# ------------------------------------------------------------------ authentication (Req 18.12)


def test_anonymous_reaches_public_routes_only(world: World) -> None:
    assert world.get("/public").json() == {"user": None}
    resp = world.get("/me")
    assert resp.status_code == 401
    assert resp.json() == {"error": "authentication_required"}
    assert resp.headers["www-authenticate"] == "Bearer"


def test_invalid_token_is_anonymous(world: World) -> None:
    assert world.get("/public", "forged").json() == {"user": None}
    resp = world.get("/me", "forged")
    assert resp.status_code == 401
    assert SECRET not in resp.text


def test_valid_token_yields_subject(world: World) -> None:
    token = world.sign_in(LEARNER_ID)
    assert world.get("/me", token).json() == {"user": LEARNER_ID, "role": LEARNER}


@pytest.mark.parametrize(
    "account",
    [{"is_active": False}, {"deletion_state": "completed"}],
    ids=["deactivated", "deleted"],
)
def test_unusable_accounts_are_unauthenticated(world: World, account: dict[str, Any]) -> None:
    token = world.sign_in(LEARNER_ID, **account)
    assert world.get("/me", token).status_code == 401


def test_deletion_pending_and_mfa_pending_are_refused(world: World) -> None:
    pending = world.sign_in(LEARNER_ID, deletion_state="pending")
    assert world.get("/me", pending).json() == {"error": "account_deletion_pending"}
    admin_without_mfa = world.sign_in(ADMIN_ID, ADMIN, mfa_enabled=False)
    assert world.get("/me", admin_without_mfa).json() == {"error": "mfa_enrolment_required"}


# ------------------------------------------------------------------ role from the DB row (Req 12.1)


def test_role_is_read_from_the_db_row_on_every_request(world: World) -> None:
    token = world.sign_in(ADMIN_ID, ADMIN)
    assert world.get("/admin", token).json() == {"secret": SECRET}

    world.accounts.accounts[ADMIN_ID] = replace(world.accounts.accounts[ADMIN_ID], role=LEARNER)
    resp = world.get("/admin", token)
    assert resp.status_code == 403
    assert resp.json() == {"error": "forbidden"}
    assert [(a.reason, a.user_id, a.route, a.method) for a in world.audits] == [("role", ADMIN_ID, "/admin", "GET")]


def test_client_supplied_role_is_ignored(world: World) -> None:
    token = world.sign_in(LEARNER_ID)
    resp = world.get("/admin?role=admin", token, headers={"X-Role": "admin", "X-User-Role": "admin"})
    assert resp.status_code == 403
    assert SECRET not in resp.text


# ------------------------------------------------------------------ revocation (Req 18.4, 18.5, 18.8)


def test_epoch_bump_in_db_rejects_older_tokens(world: World) -> None:
    token = world.sign_in(LEARNER_ID)
    world.accounts.accounts[LEARNER_ID] = replace(world.accounts.accounts[LEARNER_ID], security_epoch=1)
    assert world.get("/me", token).status_code == 401


def test_epoch_bump_in_redis_rejects_older_tokens(world: World) -> None:
    token = world.sign_in(LEARNER_ID)
    world.cache.bump_epoch(LEARNER_ID, 2)  # DB mirror not read yet by this worker
    assert world.get("/me", token).status_code == 401
    newer = world.sign_in(LEARNER_ID, token_epoch=2)
    assert world.get("/me", newer).status_code == 200


def test_revoked_session_in_redis_is_rejected_others_stay(world: World) -> None:
    first = world.sign_in(LEARNER_ID)
    second = world.sign_in(LEARNER_ID)
    world.cache.revoke_session(world.verifier.tokens[first].session_id)
    assert world.get("/me", first).status_code == 401
    assert world.get("/me", second).status_code == 200


def test_redis_down_falls_back_to_session_row(world: World) -> None:
    token = world.sign_in(LEARNER_ID)
    world.cache.available = False
    assert world.get("/me", token).status_code == 200
    assert world.accounts.session_reads == 1

    sid = world.verifier.tokens[token].session_id
    world.accounts.sessions[sid] = replace(world.accounts.sessions[sid], revoked=True)
    assert world.get("/me", token).status_code == 401


def test_redis_and_db_down_fails_closed(world: World) -> None:
    token = world.sign_in(LEARNER_ID)
    world.cache.available = False
    world.accounts.sessions_down = True
    resp = world.get("/me", token)
    assert resp.status_code == 503
    assert resp.json() == {"error": "service_unavailable"}

    world.accounts.down = True
    assert world.get("/me", token).status_code == 503
    assert world.get("/public", token).json() == {"user": None}


def test_cold_cache_reads_session_row_and_warms_epoch(world: World) -> None:
    token = world.sign_in(LEARNER_ID, warm=False)
    assert world.get("/me", token).status_code == 200
    assert world.accounts.session_reads == 1
    assert world.cache.epochs[LEARNER_ID] == 0
    assert world.get("/me", token).status_code == 200
    assert world.accounts.session_reads == 1  # warm now: one Redis round trip only


@pytest.mark.parametrize("problem", ["missing", "expired", "other_user"])
def test_cold_cache_rejects_bad_session_rows(world: World, problem: str) -> None:
    token = world.sign_in(LEARNER_ID, warm=False)
    sid = world.verifier.tokens[token].session_id
    if problem == "missing":
        del world.accounts.sessions[sid]
    elif problem == "expired":
        world.accounts.sessions[sid] = replace(world.accounts.sessions[sid], absolute_expires_at=NOW)
    else:
        world.accounts.sessions[sid] = replace(world.accounts.sessions[sid], user_id=OTHER_ID)
    assert world.get("/me", token).status_code == 401


# ------------------------------------------------------------------ ownership (Req 10.7, 12.2, 18.9)


def test_foreign_and_missing_objects_get_identical_404(world: World) -> None:
    token = world.sign_in(LEARNER_ID)
    foreign = world.get("/courses/c-other", token)
    missing = world.get("/courses/c-nope", token)
    malformed = world.get("/courses/bad-uuid", token)
    for resp in (foreign, missing, malformed):
        assert resp.status_code == 404
        assert resp.content == foreign.content == b'{"error":"not_found"}'
        assert SECRET not in resp.text
    assert dict(foreign.headers) == dict(missing.headers)
    assert world.get("/courses/c-own", token).json() == {"course": "c-own", "secret": SECRET}


def test_admin_reaches_other_users_objects(world: World) -> None:
    token = world.sign_in(ADMIN_ID, ADMIN)
    assert world.get("/courses/c-other", token).status_code == 200


def test_owner_lookup_not_run_for_anonymous_callers(world: World) -> None:
    assert world.get("/courses/c-own").status_code == 401
    assert world.lookups == []


# ------------------------------------------------------------------ configuration


def test_without_a_gate_only_public_routes_answer() -> None:
    client = TestClient(build_app(None, [], []))
    assert client.get("/public").json() == {"user": None}
    resp = client.get("/me")
    assert resp.status_code == 503
    assert SECRET not in client.get("/admin").text


def test_dev_subject_replaces_authentication() -> None:
    dev = Subject(user_id="local-user", role=ADMIN, email_verified=True)
    gate = Gate(verifier=FakeVerifier(), accounts=FakeAccounts(), dev_subject=dev, clock=lambda: NOW)
    client = TestClient(build_app(gate, [], []))
    assert client.get("/admin").json() == {"secret": SECRET}


# ------------------------------------------------------------------ Redis cache


async def test_redis_cache_reads_both_keys_in_one_mget() -> None:
    fake = FakeRedis([b"3", None])
    cache = RedisRevocationCache(fake)
    view = await cache.lookup(LEARNER_ID, "sid-1")
    assert (view.epoch, view.sid_revoked) == (3, False)
    assert fake.keys == [f"user_epoch:{LEARNER_ID}", "sid_revoked:sid-1"]

    fake.values = [None, b"1"]
    view = await cache.lookup(LEARNER_ID, "sid-1")
    assert (view.epoch, view.sid_revoked) == (None, True)


@pytest.mark.parametrize("fake", [FakeRedis(error=ConnectionError("down")), FakeRedis([b"not-int", None])])
async def test_redis_cache_errors_mean_database_fallback(fake: FakeRedis) -> None:
    with pytest.raises(RevocationCacheError):
        await RedisRevocationCache(fake).lookup(LEARNER_ID, "sid-1")


async def test_redis_cache_warms_epoch_without_overwriting() -> None:
    fake = FakeRedis()
    await RedisRevocationCache(fake, epoch_ttl_seconds=60).remember_epoch(LEARNER_ID, 4)
    assert fake.set_calls == [(f"user_epoch:{LEARNER_ID}", 4, {"nx": True, "ex": 60})]
