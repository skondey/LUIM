"""In-memory Auth_Service stack for API tests (not collected: no ``test_`` prefix).

Real collaborators throughout (as in ``tests/accounts/test_auth_service.py``):
argon2 with cheap parameters, a real Envelope and blind index, AuthTokens,
SessionManager over a JwtKeyring, MfaService with TOTP, InMemoryLockout, the
hash-chained InMemoryAuditStore, auth mail jobs run inline into a FakeMailer,
and the real Access_Gate over an adapter that reads the same in-memory stores.

:func:`attach_auth_stack` puts the pieces on ``app.state`` under the names the
routers read (``auth_service``, ``session_manager``, ``access_gate``,
``auth_rate_limiter``, ``auth_limits``, ``csrf_key``); :func:`build_auth_app`
builds a small FastAPI app with the auth and me routers and the error handlers.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote

from fastapi import FastAPI

from ddi_ai.access.gate import AccessDenied, AccountState, Gate, SessionState, access_denied_handler
from ddi_ai.access.model import ALL_ROLES
from ddi_ai.accounts.jwt_keys import JwtKeyring
from ddi_ai.accounts.lockout import InMemoryLockout
from ddi_ai.accounts.mailer import FakeMailer
from ddi_ai.accounts.mfa import Argon2Hasher, InMemoryMfaChallengeStore, InMemoryMfaStore, MfaService
from ddi_ai.accounts.service import Account, AuthService, InMemoryAccountStore, LegalVersions
from ddi_ai.accounts.sessions import InMemorySessionStore, SessionManager
from ddi_ai.accounts.tokens import AuthTokens, InMemoryAuthTokenStore
from ddi_ai.api.routers import auth as auth_routes
from ddi_ai.api.routers import me as me_routes
from ddi_ai.security.audit import InMemoryAuditStore
from ddi_ai.security.crypto import Envelope, aad, blind_index, normalise_email
from ddi_ai.security.errors import install_error_handlers
from ddi_ai.security.ratelimit import InMemoryRateLimiter
from ddi_ai.workers.auth_mail import AuthMailJobs, InlineMailQueue

KEK = "k" * 32
INDEX_KEY = "i" * 32
JWT_SECRET = "s" * 48
CSRF_KEY = "c" * 32
LEGAL = LegalVersions(terms="2026-01", privacy="2026-01")
PASSWORD = "correct horse battery"
BASE_URL = "https://learn.example.test"


class Clock:
    """Injectable UTC clock (datetime and unix seconds)."""

    def __init__(self, now: datetime | None = None) -> None:
        self.now = now or datetime(2026, 3, 2, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def ts(self) -> float:
        return self.now.timestamp()

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def fast_argon2() -> Argon2Hasher:
    return Argon2Hasher(time_cost=1, memory_cost=8, parallelism=1)


class StackGateAccounts:
    """Access_Gate ``AccountStore`` reading the stack's account, MFA and Session stores."""

    def __init__(self, accounts: InMemoryAccountStore, mfa: InMemoryMfaStore, sessions: InMemorySessionStore) -> None:
        self.accounts = accounts
        self.mfa = mfa
        self.sessions = sessions

    async def account(self, user_id: str) -> AccountState | None:
        try:
            uid = uuid.UUID(str(user_id))
        except ValueError:
            return None
        account = self.accounts.accounts.get(uid)
        if account is None:
            return None
        state = await self.mfa.get_state(uid)
        return AccountState(
            user_id=str(uid),
            role=account.role if account.role in ALL_ROLES else None,  # type: ignore[arg-type]
            security_epoch=self.sessions.epochs.get(uid, 0),
            is_active=account.is_active,
            email_verified=account.email_verified_at is not None,
            mfa_enabled=bool(state is not None and state.enabled),
            deletion_state=account.deletion_state,
        )

    async def session(self, session_id: str) -> SessionState | None:
        try:
            sid = uuid.UUID(str(session_id))
        except ValueError:
            return None
        record = await self.sessions.get(sid)
        if record is None:
            return None
        return SessionState(
            session_id=str(record.id), user_id=str(record.user_id), revoked=record.revoked_at is not None,
            absolute_expires_at=record.absolute_expires_at, kind=record.kind,
        )


@dataclass
class AuthStack:
    service: AuthService
    accounts: InMemoryAccountStore
    audit: InMemoryAuditStore
    mailer: FakeMailer
    sessions: SessionManager
    session_store: InMemorySessionStore
    mfa: MfaService
    mfa_store: InMemoryMfaStore
    keyring: JwtKeyring
    gate: Gate
    limiter: InMemoryRateLimiter
    clock: Clock

    # ------------------------------------------------------------ helpers

    def account(self, email: str) -> Account:
        key = blind_index(email, INDEX_KEY)
        found = next((a for a in self.accounts.accounts.values() if a.email_hmac == key), None)
        assert found is not None, "no account for that address"
        return found

    def add_account(self, email: str, role: str, password: str = PASSWORD, *, verified: bool = True) -> uuid.UUID:
        """Insert an account directly (Admins, Authors, verified Learners), MFA-ready."""
        uid = uuid.uuid4()
        self.accounts.add(
            Account(
                id=uid, email_hmac=blind_index(email, INDEX_KEY), password_hash=self.service.hasher.hash(password),
                role=role, email_verified_at=self.clock() if verified else None,
                email_ct=self.service.envelope.encrypt("email", normalise_email(email), aad("users", "email_ct", uid)),
            )
        )
        self.mfa_store.add_user(uid, self.accounts.accounts[uid].password_hash)
        return uid

    def mfa_ready(self, email: str) -> uuid.UUID:
        """Register the (self-signed-up) account with the MFA store, as the users row does in SQL."""
        account = self.account(email)
        if account.id not in self.mfa_store.users:
            self.mfa_store.add_user(account.id, account.password_hash)
        return account.id

    def set_role(self, email: str, role: str) -> None:
        account = self.account(email)
        self.accounts.accounts[account.id] = replace(account, role=role)

    def link_token(self, path: str, address: str) -> str:
        """Token from the last ``{path}?token=`` link mailed to ``address``."""
        bodies = [m.body for m in self.mailer.to(address)]
        assert bodies, "no mail for that address"
        found = re.search(rf"{re.escape(path)}\?token=(\S+)", bodies[-1])
        assert found, "no link in the last mail"
        return unquote(found.group(1))


def build_auth_stack(
    *,
    clock: Clock | None = None,
    keyring: JwtKeyring | None = None,
    lockout_threshold: int = 5,
) -> AuthStack:
    clock = clock or Clock()
    audit = InMemoryAuditStore(clock=clock)
    envelope = Envelope(KEK)
    for category in ("email", "profile", "mfa"):
        envelope.create_data_key(category)
    hasher = fast_argon2()
    accounts = InMemoryAccountStore(audit=audit.append)
    tokens = AuthTokens(InMemoryAuthTokenStore(), clock=clock)
    session_store = InMemorySessionStore()
    keyring = keyring or JwtKeyring.from_secret(JWT_SECRET, clock=clock)
    sessions = SessionManager(session_store, keyring, clock=clock)
    mfa_store = InMemoryMfaStore()
    holder: dict[str, AuthService] = {}

    async def on_security_event(user_id: uuid.UUID, kind: str) -> None:
        await holder["service"].on_mfa_security_event(user_id, kind)

    mfa = MfaService(
        mfa_store,
        envelope,
        on_security_event=on_security_event,
        hasher=fast_argon2(),
        challenges=InMemoryMfaChallengeStore(clock=clock.ts),
        clock=clock.ts,
    )
    mailer = FakeMailer()
    jobs = AuthMailJobs(accounts, tokens, mailer, envelope, base_url=BASE_URL, app_name="DDI-Ai")
    service = AuthService(
        accounts,
        hasher=hasher,
        tokens=tokens,
        sessions=sessions,
        mfa=mfa,
        lockout=InMemoryLockout(threshold=lockout_threshold, clock=clock.ts),
        envelope=envelope,
        audit=audit.append,
        mail=InlineMailQueue(jobs),
        index_key=INDEX_KEY,
        legal_versions=LEGAL,
        clock=clock,
    )
    holder["service"] = service
    gate = Gate(verifier=keyring, accounts=StackGateAccounts(accounts, mfa_store, session_store), clock=clock)
    return AuthStack(
        service=service, accounts=accounts, audit=audit, mailer=mailer, sessions=sessions,
        session_store=session_store, mfa=mfa, mfa_store=mfa_store, keyring=keyring, gate=gate,
        limiter=InMemoryRateLimiter(clock=clock.ts), clock=clock,
    )


def attach_auth_stack(
    app: FastAPI, stack: AuthStack, *, limits: auth_routes.AuthRateLimits | None = None, csrf_key: str | None = CSRF_KEY
) -> FastAPI:
    app.state.auth_service = stack.service
    app.state.session_manager = stack.sessions
    app.state.access_gate = stack.gate
    app.state.auth_rate_limiter = stack.limiter
    app.state.auth_limits = limits or auth_routes.AuthRateLimits(endpoint_per_minute=100, mail_per_hour=20)
    app.state.csrf_key = csrf_key
    return app


def build_auth_app(
    stack: AuthStack,
    *,
    limits: auth_routes.AuthRateLimits | None = None,
    csrf_key: str | None = CSRF_KEY,
    configure: Callable[[FastAPI], None] | None = None,
) -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)
    app.add_exception_handler(AccessDenied, access_denied_handler)
    app.include_router(auth_routes.router)
    app.include_router(me_routes.router)
    if configure is not None:
        configure(app)
    return attach_auth_stack(app, stack, limits=limits, csrf_key=csrf_key)
