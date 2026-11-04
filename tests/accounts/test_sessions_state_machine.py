"""Stateful property test for server-side Sessions (task 7.8, Property 37).

A Hypothesis ``RuleBasedStateMachine`` drives the real :class:`SessionManager`
(``InMemorySessionStore``, ``JwtKeyring.from_secret`` and the real Access_Gate
over an ``InMemoryRevocationCache``, all on one injected clock) through random
sign-in, refresh, refresh-token reuse, foreign/malformed refresh tokens,
sign-out, revoke-session, Security_Event (``revoke_all``) and clock-advance
steps, and compares every outcome against a small pure model:

* a refresh token is accepted at most once; presenting a used token is
  rejected and revokes every Session of its family (and fires the reuse hook)
* refresh never extends the absolute expiry; it is rejected once the Session is
  past its absolute lifetime or idle timeout, or revoked
* after sign-out, revoke or a Security_Event every earlier access and refresh
  token of the affected Sessions is rejected; other Sessions are unaffected
* ``list_sessions`` shows exactly the user's live Sessions, most recent first

Lifetimes are shortened (absolute 10 h, idle 3 h, access 15 min) so short
step sequences reach every boundary. Times are whole seconds, so the integer
JWT ``exp`` claims are exact. An access token presented after its Session's
absolute expiry but before its own ``exp`` is not asserted either way (the
requirements bound it only by its 15-minute lifetime).
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import Bundle, RuleBasedStateMachine, invariant, multiple, precondition, rule

from ddi_ai.access.gate import AccountState, Gate, InMemoryRevocationCache, SessionState, TokenInvalid
from ddi_ai.accounts.jwt_keys import JwtKeyring
from ddi_ai.accounts.sessions import (
    MAX_REFRESH_TOKEN_LENGTH,
    SIGNIN_REQUIRED,
    CacheRevocationPublisher,
    InMemorySessionStore,
    RefreshRejected,
    SessionAccessDenied,
    SessionManager,
)

SECRET = "state-machine-jwt-secret-" + "s" * 32
T0 = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
ABSOLUTE = timedelta(hours=10)
IDLE = timedelta(hours=3)
ACCESS = timedelta(minutes=15)
USERS = (
    uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
    uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
)

_IDLE_S = int(IDLE.total_seconds())
_ACCESS_S = int(ACCESS.total_seconds())
# Clock steps (seconds), biased towards the access-token and idle boundaries.
ADVANCES = st.one_of(
    st.sampled_from([1, 60, _ACCESS_S - 1, _ACCESS_S, _ACCESS_S + 1, 3600, _IDLE_S - 1, _IDLE_S, _IDLE_S + 1]),
    st.integers(min_value=1, max_value=4 * 3600),
)
# Refresh tokens the manager never issued: empty, too long, or unknown.
FOREIGN_TOKENS = st.one_of(
    st.just(""),
    st.text(min_size=1, max_size=60),
    st.text(alphabet="xy", min_size=MAX_REFRESH_TOKEN_LENGTH + 1, max_size=MAX_REFRESH_TOKEN_LENGTH + 20),
)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class StoreAccounts:
    """Gate AccountStore reading the same in-memory Session store (epochs and Session rows)."""

    def __init__(self, store: InMemorySessionStore) -> None:
        self.store = store

    async def account(self, user_id: str) -> AccountState | None:
        uid = uuid.UUID(user_id)
        return AccountState(user_id=str(uid), role="student", security_epoch=self.store.epochs.get(uid, 0),
                            email_verified=True)

    async def session(self, session_id: str) -> SessionState | None:
        rec = await self.store.get(uuid.UUID(session_id))
        if rec is None:
            return None
        return SessionState(str(rec.id), str(rec.user_id), rec.revoked_at is not None, rec.absolute_expires_at,
                            rec.kind)


# ------------------------------------------------------------------ model


@dataclass
class ModelSession:
    id: uuid.UUID
    user: uuid.UUID
    family: uuid.UUID
    last_used: datetime
    absolute: datetime
    revoked: bool = False

    def live(self, now: datetime) -> bool:
        return not self.revoked and now < self.absolute and now < self.last_used + IDLE


@dataclass
class ModelRefresh:
    session_id: uuid.UUID
    expires_at: datetime
    used: bool = False


@dataclass(frozen=True)
class ModelAccess:
    token: str
    session_id: uuid.UUID
    user: uuid.UUID
    epoch: int
    exp: int  # JWT exp claim (whole seconds)


def _other(user: uuid.UUID) -> uuid.UUID:
    return USERS[1] if user == USERS[0] else USERS[0]


# Feature: paid-access-security-and-assistant, Property 37: Session state machine
class SessionStateMachine(RuleBasedStateMachine):
    """**Validates: Requirements 6.10, 18.2, 18.3, 18.4, 18.5, 18.8, 18.10, 18.11, 18.12**"""

    refresh_tokens = Bundle("refresh_tokens")

    def __init__(self) -> None:
        super().__init__()
        self.loop = asyncio.new_event_loop()
        self.clock = Clock(T0)
        self.store = InMemorySessionStore()
        self.cache = InMemoryRevocationCache()
        self.keyring = JwtKeyring.from_secret(SECRET, clock=self.clock, access_ttl=ACCESS)
        self.reuse_events: list = []
        self.audit: list = []
        self.manager = SessionManager(
            self.store,
            self.keyring,
            publisher=CacheRevocationPublisher(self.cache),
            audit=self.audit.append,
            on_reuse=self.reuse_events.append,
            absolute_ttl=ABSOLUTE,
            idle_ttl=IDLE,
            clock=self.clock,
        )
        self.gate = Gate(verifier=self.keyring, accounts=StoreAccounts(self.store), cache=self.cache,
                         clock=self.clock)
        # Model state.
        self.sessions: dict[uuid.UUID, ModelSession] = {}
        self.refresh_model: dict[str, ModelRefresh] = {}
        self.access: list[ModelAccess] = []
        self.epochs: dict[uuid.UUID, int] = dict.fromkeys(USERS, 0)

    def teardown(self) -> None:
        self.loop.close()

    def run(self, coro):  # noqa: ANN001, ANN201 - small test helper
        return self.loop.run_until_complete(coro)

    def _track_access(self, token: str, session: ModelSession, now: datetime) -> None:
        claims = self.keyring.verify_access_sync(token)
        assert claims.user_id == str(session.user)
        assert claims.session_id == str(session.id)
        assert claims.epoch == self.epochs[session.user]
        exp = int(claims.expires_at.timestamp())
        assert exp == int((now + ACCESS).timestamp())
        self.access.append(ModelAccess(token, session.id, session.user, claims.epoch, exp))

    def _draw_session(self, data: st.DataObject) -> ModelSession:
        # Session ids are uuid4 (random per replay), so sorting by id would map the same draw to a
        # different Session on replay. ``self.sessions`` is rebuilt per example in creation order,
        # which depends only on the step sequence, so index into that instead.
        sid = data.draw(st.sampled_from(list(self.sessions)), label="session")
        return self.sessions[sid]

    def _revoked_snapshot(self) -> dict[uuid.UUID, bool]:
        return {sid: rec.revoked_at is not None for sid, rec in self.store.sessions.items()}

    # ---------------------------------------------------------------- sign-in

    @rule(target=refresh_tokens, user=st.sampled_from(USERS), join_family=st.booleans(), data=st.data())
    def sign_in(self, user: uuid.UUID, join_family: bool, data: st.DataObject) -> str:
        # Families in first-seen (creation) order; family ids are random uuid4, so never sort by them.
        families = list(dict.fromkeys(s.family for s in self.sessions.values() if s.user == user))
        family = data.draw(st.sampled_from(families), label="family") if join_family and families else None
        now = self.clock.now

        pair = self.run(self.manager.create(user, family_id=family))

        rec = pair.session
        assert rec.user_id == user
        assert rec.created_at == now and rec.last_used_at == now
        assert rec.absolute_expires_at == now + ABSOLUTE
        if family is not None:
            assert rec.family_id == family
        assert rec.id not in self.sessions
        assert pair.refresh_expires_at == min(now + IDLE, now + ABSOLUTE)
        assert pair.access_expires_at == now + ACCESS

        session = ModelSession(rec.id, user, rec.family_id, now, rec.absolute_expires_at)
        self.sessions[rec.id] = session
        self.refresh_model[pair.refresh_token] = ModelRefresh(rec.id, pair.refresh_expires_at)
        self._track_access(pair.access_token, session, now)
        return pair.refresh_token

    # ---------------------------------------------------------------- refresh

    @rule(target=refresh_tokens, token=refresh_tokens)
    def refresh(self, token: str):  # noqa: ANN201 - returns a token or multiple()
        now = self.clock.now
        model = self.refresh_model[token]
        session = self.sessions[model.session_id]
        if model.used:
            expected = "reused"
        elif not (now < model.expires_at and session.live(now)):
            expected = "invalid"
        else:
            expected = "rotated"

        if expected == "rotated":
            pair = self.run(self.manager.refresh(token))
            assert pair.refresh_token != token and pair.refresh_token not in self.refresh_model
            assert pair.session.id == session.id
            assert pair.session.family_id == session.family
            assert pair.session.last_used_at == now
            # Rotation never extends the absolute expiry (Req 18.2).
            assert pair.session.absolute_expires_at == session.absolute
            assert pair.refresh_expires_at == min(now + IDLE, session.absolute)
            assert pair.refresh_expires_at <= session.absolute
            model.used = True
            session.last_used = now
            self.refresh_model[pair.refresh_token] = ModelRefresh(session.id, pair.refresh_expires_at)
            self._track_access(pair.access_token, session, now)
            return pair.refresh_token

        events_before = len(self.reuse_events)
        with pytest.raises(RefreshRejected) as excinfo:
            self.run(self.manager.refresh(token))
        assert excinfo.value.reason == expected
        assert excinfo.value.code == SIGNIN_REQUIRED
        if expected == "reused":
            # Every Session of the family is revoked (Req 18.3).
            for other in self.sessions.values():
                if other.family == session.family:
                    other.revoked = True
            assert len(self.reuse_events) == events_before + 1
            event = self.reuse_events[-1]
            assert event.family_id == str(session.family)
            assert event.session_id == str(session.id)
            assert str(session.id) in event.revoked_session_ids
        else:
            assert len(self.reuse_events) == events_before
        return multiple()

    @rule(token=FOREIGN_TOKENS)
    def refresh_foreign_token(self, token: str) -> None:
        if token in self.refresh_model:
            return
        before = self._revoked_snapshot()
        with pytest.raises(RefreshRejected) as excinfo:
            self.run(self.manager.refresh(token))
        expected = "malformed" if not token or len(token) > MAX_REFRESH_TOKEN_LENGTH else "unknown"
        assert excinfo.value.reason == expected
        assert excinfo.value.code == SIGNIN_REQUIRED
        assert self._revoked_snapshot() == before

    # ---------------------------------------------------------------- revocation

    @precondition(lambda self: self.sessions)
    @rule(data=st.data(), mode=st.sampled_from(["owner", "anonymous", "other_user", "unknown_id"]))
    def sign_out(self, data: st.DataObject, mode: str) -> None:
        if mode == "unknown_id":
            before = self._revoked_snapshot()
            result = self.run(self.manager.sign_out(uuid.uuid4()))
            assert result.session_ids == ()
            assert self._revoked_snapshot() == before
            return
        session = self._draw_session(data)
        if mode == "other_user":
            before = self._revoked_snapshot()
            with pytest.raises(SessionAccessDenied):
                self.run(self.manager.sign_out(session.id, user_id=_other(session.user)))
            assert self._revoked_snapshot() == before
            return
        user_id = session.user if mode == "owner" else None
        result = self.run(self.manager.sign_out(session.id, user_id=user_id))
        assert result.session_ids == (() if session.revoked else (str(session.id),))
        assert result.propagated is True
        session.revoked = True

    @precondition(lambda self: self.sessions)
    @rule(data=st.data(), as_owner=st.booleans())
    def revoke_session(self, data: st.DataObject, as_owner: bool) -> None:
        session = self._draw_session(data)
        if not as_owner:
            before = self._revoked_snapshot()
            with pytest.raises(SessionAccessDenied):
                self.run(self.manager.revoke(_other(session.user), session.id))
            assert self._revoked_snapshot() == before
            return
        result = self.run(self.manager.revoke(session.user, session.id))
        assert result.session_ids == (() if session.revoked else (str(session.id),))
        assert result.propagated is True
        session.revoked = True

    @rule(user=st.sampled_from(USERS))
    def security_event(self, user: uuid.UUID) -> None:
        expected = tuple(sorted(str(s.id) for s in self.sessions.values() if s.user == user and not s.revoked))
        self.epochs[user] += 1

        result = self.run(self.manager.revoke_all(user))

        assert result.epoch == self.epochs[user]
        assert result.session_ids == expected
        assert result.propagated is True
        for session in self.sessions.values():
            if session.user == user:
                session.revoked = True

    # ---------------------------------------------------------------- clock

    @rule(seconds=ADVANCES)
    def advance_clock(self, seconds: int) -> None:
        self.clock.now += timedelta(seconds=seconds)

    # ---------------------------------------------------------------- access tokens

    @precondition(lambda self: self.access)
    @rule()
    def present_access_tokens(self) -> None:
        now = self.clock.now
        for issued in self.access:
            session = self.sessions[issued.session_id]
            rejected = session.revoked or issued.epoch < self.epochs[issued.user] or now.timestamp() >= issued.exp
            if rejected:
                with pytest.raises(TokenInvalid):
                    self.run(self.gate.authenticate(issued.token))
            elif now < session.absolute:
                subject = self.run(self.gate.authenticate(issued.token))
                assert subject.user_id == str(issued.user)
            # else: past the Session's absolute expiry but within the token's own exp; not asserted.

    # ---------------------------------------------------------------- invariants

    @invariant()
    def store_matches_model(self) -> None:
        assert set(self.store.sessions) == set(self.sessions)
        for sid, session in self.sessions.items():
            rec = self.store.sessions[sid]
            assert (rec.revoked_at is not None) == session.revoked
            assert rec.last_used_at == session.last_used
            assert rec.absolute_expires_at == session.absolute
        assert {u: self.store.epochs.get(u, 0) for u in USERS} == self.epochs

    @invariant()
    def list_sessions_shows_only_own_live_sessions(self) -> None:
        now = self.clock.now
        for user in USERS:
            own = [s for s in self.sessions.values() if s.user == user]
            current = own[-1].id if own else None
            views = self.run(self.manager.list_sessions(user, current_session_id=current))
            expected = {str(s.id) for s in own if s.live(now)}
            assert [v.id for v in views if v.id in expected] == [v.id for v in views]
            assert {v.id for v in views} == expected
            assert len(views) == len(expected)
            last_used = [v.last_used_at for v in views]
            assert last_used == sorted(last_used, reverse=True)
            for view in views:
                assert view.current == (current is not None and view.id == str(current))


SessionStateMachine.TestCase.settings = settings(max_examples=60, stateful_step_count=40, deadline=None)
TestSessionStateMachine = SessionStateMachine.TestCase
