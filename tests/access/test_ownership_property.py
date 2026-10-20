"""Property 41: Foreign objects are indistinguishable from missing ones (task 6.6).

Two layers are exercised, both with in-memory fakes (no database, no Redis):

* API: a FastAPI app with the real :class:`~ddi_ai.access.gate.Gate`,
  ``require(Policy(owner=owner_by_path_param(...)))``, the
  :func:`~ddi_ai.access.gate.access_denied_handler` and the
  :class:`~ddi_ai.access.middleware.DefaultDenyMiddleware`, serving read and
  delete endpoints for every kind of user-owned object (Custom_Course, run,
  voice profile, Entitlement, Credit_Ledger entry, assistant conversation,
  Session). A Learner or Author requesting another user's object (id in any
  accepted spelling) gets exactly the response (status, body, headers) of a
  non-existent or malformed id on the same endpoint; no handler runs, nothing
  is audited and no object changes. The owner still reaches the object.
* SPA: :func:`~ddi_ai.api.routers.access.check_route` answers the same for
  another user's Custom_Course as for an unknown slug.
"""

from __future__ import annotations

import string
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from ddi_ai.access.gate import (
    GATE_STATE_ATTR,
    AccessClaims,
    AccessDenied,
    AccountState,
    Gate,
    RequiredScope,
    SessionState,
    TokenInvalid,
    access_denied_handler,
    owner_by_path_param,
    require,
)
from ddi_ai.access.middleware import AccessRefusal, DefaultDenyMiddleware
from ddi_ai.access.model import AUTHOR, LEARNER, Policy, Role, Scope, Subject
from ddi_ai.api.routers.access import ALLOWED, AccessCheck, OwnedCourse, check_route

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
NOT_FOUND_BODY = {"error": "not_found"}
CALLER_ROLES: tuple[Role, ...] = (LEARNER, AUTHOR)  # Req 12.2: Learners and Authors

# User-owned object kinds (Req 10.7, 11.7, 12.2, 18.9) and their API paths.
KINDS: dict[str, str] = {
    "custom_course": "/api/custom-courses/{object_id}",
    "run": "/api/runs/{object_id}",
    "voice_profile": "/api/voice/profiles/{object_id}",
    "entitlement": "/api/me/entitlements/{object_id}",
    "ledger_entry": "/api/me/ledger/{object_id}",
    "conversation": "/api/assistant/conversations/{object_id}",
    "session": "/api/me/sessions/{object_id}",
}
METHODS = ("GET", "DELETE")
ID_FORMS = ("canonical", "upper", "hex")


def canonical(raw: str) -> str:
    """Canonical object id; raises ``ValueError`` for malformed ids (like a UUID column)."""
    return str(uuid.UUID(raw))


def render(object_id: uuid.UUID, form: str) -> str:
    if form == "upper":
        return str(object_id).upper()
    if form == "hex":
        return object_id.hex
    return str(object_id)


# --- in-memory fakes ---------------------------------------------------------------------


@dataclass(frozen=True)
class Owned:
    owner_id: str
    secret: str


@dataclass
class ObjectStore:
    objects: dict[str, dict[str, Owned]] = field(default_factory=lambda: {kind: {} for kind in KINDS})
    calls: list[tuple[str, str]] = field(default_factory=list)

    def lookup(self, kind: str):
        def owner_of(raw: str) -> str | None:
            obj = self.objects[kind].get(canonical(raw))
            return None if obj is None else obj.owner_id

        return owner_of

    def snapshot(self) -> dict[str, dict[str, Owned]]:
        return {kind: dict(items) for kind, items in self.objects.items()}


class FakeVerifier:
    def __init__(self) -> None:
        self.tokens: dict[str, AccessClaims] = {}

    def verify_access(self, token: str) -> AccessClaims:
        claims = self.tokens.get(token)
        if claims is None:
            raise TokenInvalid("unknown token")
        return claims


class FakeAccounts:
    def __init__(self) -> None:
        self.accounts: dict[str, AccountState] = {}
        self.sessions: dict[str, SessionState] = {}

    async def account(self, user_id: str) -> AccountState | None:
        return self.accounts.get(user_id)

    async def session(self, session_id: str) -> SessionState | None:
        return self.sessions.get(session_id)


# --- app builder -------------------------------------------------------------------------


@dataclass
class Built:
    app: FastAPI
    store: ObjectStore
    tokens: dict[str, str]  # user id -> bearer token
    audited: list[AccessRefusal]


def _endpoints(store: ObjectStore, kind: str, spec: Policy):
    async def read_object(object_id: str, _subject: Subject = Depends(require(spec))) -> dict[str, Any]:
        store.calls.append(("GET", kind))
        return {"id": object_id, "secret": store.objects[kind][canonical(object_id)].secret}

    async def delete_object(object_id: str, _subject: Subject = Depends(require(spec))) -> dict[str, Any]:
        store.calls.append(("DELETE", kind))
        del store.objects[kind][canonical(object_id)]
        return {"deleted": object_id}

    return read_object, delete_object


def build(users: list[tuple[str, Role]], objects: list[tuple[str, str, str]]) -> Built:
    store = ObjectStore()
    for kind, object_id, owner_id in objects:
        store.objects[kind][object_id] = Owned(owner_id, f"secret-{object_id}")

    verifier, accounts, tokens = FakeVerifier(), FakeAccounts(), {}
    for user_id, role in users:
        session_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"sid:{user_id}"))
        token = f"tok-{user_id}"
        tokens[user_id] = token
        verifier.tokens[token] = AccessClaims(user_id=user_id, session_id=session_id, epoch=0)
        accounts.accounts[user_id] = AccountState(
            user_id=user_id, role=role, email_verified=True, mfa_enabled=True
        )
        accounts.sessions[session_id] = SessionState(session_id=session_id, user_id=user_id)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    setattr(app.state, GATE_STATE_ATTR, Gate(verifier=verifier, accounts=accounts, clock=lambda: NOW))
    app.add_exception_handler(AccessDenied, access_denied_handler)
    for kind, path in KINDS.items():
        spec = Policy(owner=owner_by_path_param("object_id", store.lookup(kind)))
        read_object, delete_object = _endpoints(store, kind, spec)
        app.add_api_route(path, read_object, methods=["GET"])
        app.add_api_route(path, delete_object, methods=["DELETE"])
    audited: list[AccessRefusal] = []
    app.add_middleware(DefaultDenyMiddleware, audit=audited.append)
    return Built(app, store, tokens, audited)


# --- strategies --------------------------------------------------------------------------

malformed_ids = st.text(alphabet=string.ascii_letters + string.digits + "-_", min_size=1, max_size=40)


@st.composite
def api_scenarios(draw) -> dict[str, Any]:
    user_ids = [str(u) for u in draw(st.lists(st.uuids(), min_size=2, max_size=4, unique=True))]
    users = [(uid, draw(st.sampled_from(CALLER_ROLES))) for uid in user_ids]
    caller = user_ids[0]

    object_ids = draw(st.lists(st.uuids(), min_size=1, max_size=8, unique=True))
    foreign_id = object_ids[0]
    kind = draw(st.sampled_from(sorted(KINDS)))
    foreign_owner = draw(st.sampled_from(user_ids[1:]))
    objects = [(kind, str(foreign_id), foreign_owner)]
    for extra in object_ids[1:]:  # other objects, some owned by the caller
        objects.append((draw(st.sampled_from(sorted(KINDS))), str(extra), draw(st.sampled_from(user_ids))))

    if draw(st.booleans()):
        missing_raw = render(draw(st.uuids()), draw(st.sampled_from(ID_FORMS)))
    else:
        missing_raw = draw(malformed_ids)
    try:
        missing_key = canonical(missing_raw)
    except ValueError:
        missing_key = None
    assume(missing_key not in {object_id for _, object_id, _ in objects})

    return {
        "users": users,
        "objects": objects,
        "caller": caller,
        "kind": kind,
        "foreign_raw": render(foreign_id, draw(st.sampled_from(ID_FORMS))),
        "foreign_owner": foreign_owner,
        "missing_raw": missing_raw,
        "method": draw(st.sampled_from(METHODS)),
    }


# --- properties --------------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 41: Foreign objects are indistinguishable from missing ones
@settings(max_examples=100, deadline=None)
@given(scenario=api_scenarios())
def test_foreign_object_response_equals_missing_object_response(scenario: dict[str, Any]) -> None:
    """For any Learner or Author and any user-owned object of another user, the API
    response (status, body, headers) equals the one for a non-existent id, no handler
    runs, nothing is audited and the object is unchanged.

    **Validates: Requirements 10.7, 11.7, 12.2, 18.9**
    """
    built = build(scenario["users"], scenario["objects"])
    path = KINDS[scenario["kind"]]
    method = scenario["method"]
    caller_headers = {"Authorization": f"Bearer {built.tokens[scenario['caller']]}"}
    before = built.store.snapshot()

    with TestClient(built.app) as client:
        foreign = client.request(
            method, path.format(object_id=scenario["foreign_raw"]), headers=caller_headers
        )
        missing = client.request(
            method, path.format(object_id=scenario["missing_raw"]), headers=caller_headers
        )

        assert foreign.status_code == missing.status_code == 404
        assert foreign.content == missing.content
        assert foreign.json() == NOT_FOUND_BODY
        assert dict(foreign.headers) == dict(missing.headers)
        assert "secret-" not in foreign.text
        assert built.store.calls == []  # no handler ran, for either request
        assert built.store.snapshot() == before  # nothing changed
        assert built.audited == []  # 404s are not role refusals

        # The same object, requested by its owner, is reachable: the 404 is ownership.
        owner_headers = {"Authorization": f"Bearer {built.tokens[scenario['foreign_owner']]}"}
        own = client.get(path.format(object_id=scenario["foreign_raw"]), headers=owner_headers)
        assert own.status_code == 200
        assert own.json()["secret"].startswith("secret-")


class FakeCatalogue:
    """Custom courses by slug; unknown slugs answered per ``missing_mode``."""

    def __init__(self, owners: dict[str, str], missing_mode: str) -> None:
        self.owners = owners
        self.missing_mode = missing_mode

    def course(self, slug: str) -> RequiredScope | OwnedCourse | None:
        if slug in self.owners:
            return OwnedCourse(self.owners[slug])
        if self.missing_mode == "lookup_error":
            raise LookupError(slug)
        if self.missing_mode == "orphan":
            return OwnedCourse(None)
        return None

    def program_builder(self) -> RequiredScope:
        return RequiredScope(Scope.program_builder())


slugs = st.from_regex(r"[a-z0-9][a-z0-9-]{0,30}", fullmatch=True).filter(lambda s: s != "new")


# Feature: paid-access-security-and-assistant, Property 41: Foreign objects are indistinguishable from missing ones
@settings(max_examples=100, deadline=None)
@given(
    caller_id=st.uuids().map(str),
    owner_id=st.uuids().map(str),
    caller_role=st.sampled_from(CALLER_ROLES),
    owner_role=st.sampled_from(CALLER_ROLES),
    course_slugs=st.lists(slugs, min_size=2, max_size=5, unique=True),
    caller_owns_others=st.booleans(),
    missing_mode=st.sampled_from(("none", "lookup_error", "orphan")),
)
def test_foreign_custom_course_page_equals_missing_course_page(
    caller_id: str,
    owner_id: str,
    caller_role: Role,
    owner_role: Role,
    course_slugs: list[str],
    caller_owns_others: bool,
    missing_mode: str,
) -> None:
    """The SPA access check answers the same for another user's Custom_Course as
    for a course that does not exist; the owner may open it.

    **Validates: Requirements 10.7, 11.7, 12.2**
    """
    assume(caller_id != owner_id)
    foreign_slug, missing_slug, *others = course_slugs
    owners = {foreign_slug: owner_id}
    owners.update({slug: caller_id if caller_owns_others else owner_id for slug in others})
    catalogue = FakeCatalogue(owners, missing_mode)
    caller = Subject(user_id=caller_id, role=caller_role, email_verified=True)
    owner = Subject(user_id=owner_id, role=owner_role, email_verified=True)

    foreign = check_route(caller, f"/courses/{foreign_slug}", catalogue, NOW)
    missing = check_route(caller, f"/courses/{missing_slug}", catalogue, NOW)

    assert foreign == missing == AccessCheck(allow=False, reason="not_found", redirect=None)
    assert foreign.body() == missing.body()
    assert check_route(owner, f"/courses/{foreign_slug}", catalogue, NOW) == ALLOWED
