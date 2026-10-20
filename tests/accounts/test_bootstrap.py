"""Bootstrap Admin (task 7.15, Req 5.3): example tests over the in-memory stores.

Real collaborators: argon2id with cheap parameters, a real Envelope and blind
index, the hash-chained InMemoryAuditStore and the Pwned Passwords client over
an httpx MockTransport.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")

import httpx  # noqa: E402

from ddi_ai.accounts.bootstrap import (  # noqa: E402
    ACTION_BOOTSTRAP_ADMIN,
    BootstrapRefused,
    InMemoryBootstrapStore,
    bootstrap_admin,
    bootstrap_store_for,
    run_startup_bootstrap,
)
from ddi_ai.accounts.breach import BreachChecker, sha1_prefix_suffix  # noqa: E402
from ddi_ai.accounts.mfa import Argon2Hasher  # noqa: E402
from ddi_ai.accounts.service import Account, InMemoryAccountStore, account_email  # noqa: E402
from ddi_ai.security.audit import ANONYMOUS_ACTOR, InMemoryAuditStore  # noqa: E402
from ddi_ai.security.crypto import Envelope, blind_index  # noqa: E402

KEK = "k" * 32
INDEX_KEY = "i" * 32
PASSWORD = "correct horse battery staple"
EMAIL = "  Admin@Example.com "
NORMALISED = "admin@example.com"
NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


def clock() -> datetime:
    return NOW


class Env:
    def __init__(self) -> None:
        self.audit = InMemoryAuditStore(clock=clock)
        self.accounts = InMemoryAccountStore(audit=self.audit.append)
        self.store = InMemoryBootstrapStore(self.accounts)
        self.envelope = Envelope(KEK)
        self.envelope.create_data_key("email")
        self.hasher = Argon2Hasher(time_cost=1, memory_cost=8, parallelism=1)

    async def bootstrap(self, email: object = EMAIL, password: object = PASSWORD, **kwargs):
        return await bootstrap_admin(
            email, password, store=self.store, hasher=self.hasher, envelope=self.envelope,
            index_key=INDEX_KEY, clock=clock, **kwargs,
        )

    def add(self, email: str, role: str | None, *, is_active: bool = True) -> Account:
        return self.accounts.add(
            Account(
                id=uuid.uuid4(), email_hmac=blind_index(email, INDEX_KEY), password_hash="x",
                role=role, is_active=is_active,
            )
        )

    def config(self, email: str | None = NORMALISED, password: str | None = None) -> SimpleNamespace:
        secret = SimpleNamespace(get_secret_value=lambda: password) if password is not None else None
        return SimpleNamespace(
            auth=SimpleNamespace(bootstrap_admin_email=email),
            secrets=SimpleNamespace(bootstrap_admin_password=secret, ddi_index_key=INDEX_KEY),
        )

    async def startup(self, config: SimpleNamespace, environ: dict[str, str] | None = None):
        return await run_startup_bootstrap(
            config, store=self.store, hasher=self.hasher, envelope=self.envelope,
            breach=BreachChecker(enabled=False), environ=environ or {}, clock=clock,
        )


@pytest.fixture
def env() -> Env:
    return Env()


def _breach_transport(password: str) -> httpx.MockTransport:
    _, suffix = sha1_prefix_suffix(password)
    return httpx.MockTransport(lambda request: httpx.Response(200, text=f"{suffix}:42\nABCDEF:0\n"))


# ---------------------------------------------------------------- creation


async def test_creates_verified_admin_stored_like_registration(env: Env) -> None:
    result = await env.bootstrap()

    account = env.accounts.accounts[result.user_id]
    assert account.role == "admin"
    assert account.email_verified_at == NOW
    assert account.is_active and account.deletion_state is None
    assert account.email_hmac == blind_index(NORMALISED, INDEX_KEY)
    assert account_email(account, env.envelope) == NORMALISED
    assert account.email_ct is not None and NORMALISED.encode() not in account.email_ct
    assert account.password_hash != PASSWORD and env.hasher.verify(account.password_hash, PASSWORD)

    [record] = env.audit.records
    assert record.action == ACTION_BOOTSTRAP_ADMIN and record.outcome == "success"
    assert record.actor_id == ANONYMOUS_ACTOR
    assert record.target_id == str(result.user_id)
    assert record.details == {"source": "cli", "role": "admin"}
    assert (await env.audit.verify()).ok


async def test_inactive_admin_does_not_block_bootstrap(env: Env) -> None:
    env.add("old-admin@example.com", "admin", is_active=False)
    result = await env.bootstrap()
    assert env.accounts.accounts[result.user_id].role == "admin"


# ---------------------------------------------------------------- refusals (nothing changes)


async def test_refuses_when_active_admin_exists(env: Env) -> None:
    env.add("admin2@example.com", "admin")
    before = dict(env.accounts.accounts)

    with pytest.raises(BootstrapRefused) as info:
        await env.bootstrap()

    assert info.value.code == "admin_exists"
    assert "already exists" in str(info.value)
    assert env.accounts.accounts == before
    assert env.audit.records == []


async def test_refuses_existing_address_without_touching_it(env: Env) -> None:
    learner = env.add(NORMALISED, "student")

    with pytest.raises(BootstrapRefused) as info:
        await env.bootstrap()

    assert info.value.code == "email_exists"
    assert env.accounts.accounts == {learner.id: learner}
    assert env.audit.records == []


@pytest.mark.parametrize(
    ("email", "password", "code"),
    [
        ("not-an-email", PASSWORD, "email_invalid"),
        (EMAIL, "short", "password_policy"),
        (EMAIL, "tab\tin the password", "password_policy"),
    ],
)
async def test_refuses_invalid_input(env: Env, email: str, password: str, code: str) -> None:
    with pytest.raises(BootstrapRefused) as info:
        await env.bootstrap(email, password)
    assert info.value.code == code
    assert env.accounts.accounts == {} and env.audit.records == []


async def test_refuses_breached_password(env: Env) -> None:
    breach = BreachChecker(transport=_breach_transport(PASSWORD))
    with pytest.raises(BootstrapRefused) as info:
        await env.bootstrap(breach=breach)
    assert info.value.code == "password_breached"
    assert env.accounts.accounts == {} and env.audit.records == []


async def test_breach_check_failure_fails_open(env: Env) -> None:
    breach = BreachChecker(transport=httpx.MockTransport(lambda request: httpx.Response(503)))
    result = await env.bootstrap(breach=breach)
    assert result.user_id in env.accounts.accounts


async def test_failed_audit_write_creates_nothing(env: Env) -> None:
    async def failing(entry):  # noqa: ANN001
        raise RuntimeError("audit store down")

    store = InMemoryBootstrapStore(env.accounts, audit=failing)
    with pytest.raises(RuntimeError):
        await bootstrap_admin(
            EMAIL, PASSWORD, store=store, hasher=env.hasher, envelope=env.envelope, index_key=INDEX_KEY, clock=clock
        )
    assert env.accounts.accounts == {}


def test_bootstrap_store_for_in_memory(env: Env) -> None:
    assert isinstance(bootstrap_store_for(env.accounts), InMemoryBootstrapStore)


# ---------------------------------------------------------------- startup


async def test_startup_creates_admin_from_env_password(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    result = await env.startup(env.config(), environ={"BOOTSTRAP_ADMIN_PASSWORD": PASSWORD})

    assert result is not None and env.accounts.accounts[result.user_id].role == "admin"
    [record] = env.audit.records
    assert record.details["source"] == "startup"
    assert PASSWORD not in caplog.text and NORMALISED not in caplog.text


async def test_startup_uses_secret_from_config(env: Env) -> None:
    result = await env.startup(env.config(password=PASSWORD))
    assert result is not None


@pytest.mark.parametrize(
    ("email", "password"), [(None, PASSWORD), (NORMALISED, None), (None, None)]
)
async def test_startup_noop_when_unset(env: Env, email: str | None, password: str | None) -> None:
    assert await env.startup(env.config(email=email, password=password)) is None
    assert env.accounts.accounts == {} and env.audit.records == []


async def test_startup_noop_when_active_admin_exists(env: Env) -> None:
    admin = env.add("admin2@example.com", "admin")
    assert await env.startup(env.config(password=PASSWORD)) is None
    assert env.accounts.accounts == {admin.id: admin} and env.audit.records == []


async def test_startup_refusal_is_logged_without_password(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    weak = "weak-pass"
    assert await env.startup(env.config(password=weak)) is None
    assert "password_policy" in caplog.text and weak not in caplog.text
    assert env.accounts.accounts == {}


# ---------------------------------------------------------------- CLI


def test_cli_bootstrap_command(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from ddi_ai.cli import main
    from ddi_ai.config import loader

    prompts: list[int] = []

    def prompt() -> str:
        prompts.append(1)
        return PASSWORD

    async def run_bootstrap(email: str, password: str, config: object):
        return await env.bootstrap(email, password)

    monkeypatch.setattr(loader, "load_config", lambda profile=None: env.config())
    monkeypatch.setattr(main, "_prompt_password", prompt)
    monkeypatch.setattr(main, "_bootstrap_admin", run_bootstrap)
    runner = CliRunner()

    first = runner.invoke(main.app, ["admin", "bootstrap", "--email", NORMALISED])
    assert first.exit_code == main.EXIT_OK, first.output
    assert "Admin created" in first.output and PASSWORD not in first.output
    assert len(env.accounts.accounts) == 1

    second = runner.invoke(main.app, ["admin", "bootstrap", "--email", "other@example.com"])
    assert second.exit_code == main.EXIT_FAILURE
    assert "already exists" in second.output
    assert len(env.accounts.accounts) == 1 and len(prompts) == 2


def test_cli_rejects_weak_password_before_database(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from ddi_ai.cli import main
    from ddi_ai.config import loader

    async def must_not_run(*args: object) -> None:
        raise AssertionError("database work after a weak password")

    monkeypatch.setattr(loader, "load_config", lambda profile=None: env.config())
    monkeypatch.setattr(main, "_prompt_password", lambda: "short")
    monkeypatch.setattr(main, "_bootstrap_admin", must_not_run)

    result = CliRunner().invoke(main.app, ["admin", "bootstrap", "--email", NORMALISED])
    assert result.exit_code == main.EXIT_USAGE
    assert "12 to 128" in result.output
