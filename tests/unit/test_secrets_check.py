"""Unit tests for the production secret check (Req 16.4, 16.5).

Configs are plain namespaces so the tests don't depend on which secrets the
current ``SecretsSection`` defines; one test runs against a real ``AppConfig``.
Placeholders are passed explicitly unless a test is about parsing them.
"""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from ddi_ai.security.secrets_check import (
    DATABASE_PASSWORD_SETTING,
    REPO_ROOT,
    SecretProblem,
    check_production_secrets,
    enforce_or_exit,
    load_placeholders,
    parse_example_env,
)

STRONG = {
    "jwt_secret": "j" * 40,
    "secret_key": "s" * 40,
    "ddi_data_kek": "k" * 40,
    "ddi_index_key": "i" * 40,
    "ddi_signing_key": "g" * 40,
    "stripe_secret_key": "sk_live_realistic_value",
    "stripe_webhook_secret": "whsec_realistic_value",
    "anthropic_api_key": "sk-ant-realistic",
    "elevenlabs_api_key": "el-realistic",
}
DB_PASSWORD = "p" * 40
NO_PLACEHOLDERS: frozenset[str] = frozenset()


def _config(*, profile="prod", db_password=DB_PASSWORD, billing="stripe", **overrides):
    values = {**STRONG, **overrides}
    secrets = SimpleNamespace(**{k: (None if v is None else SecretStr(v)) for k, v in values.items()})
    url = "postgresql://ddi_ai@db:5432/ddi_ai" if db_password is None else (
        f"postgresql://ddi_ai:{db_password}@db:5432/ddi_ai"
    )
    return SimpleNamespace(
        profile=profile,
        secrets=secrets,
        database=SimpleNamespace(url=url),
        llm=SimpleNamespace(default_provider="anthropic", router={}),
        voice=SimpleNamespace(engine="elevenlabs", stock_voice=SimpleNamespace(enabled=True, provider="elevenlabs")),
        rag=SimpleNamespace(enabled=False),
        billing=SimpleNamespace(provider=billing),
    )


def _problems(config, placeholders=NO_PLACEHOLDERS):
    return {(p.setting, p.reason) for p in check_production_secrets(config, placeholders=placeholders)}


def test_all_valid_secrets_pass():
    assert check_production_secrets(_config(), placeholders=NO_PLACEHOLDERS) == []


def test_missing_secret_is_named():
    assert _problems(_config(jwt_secret=None)) == {("JWT_SECRET", "missing")}


def test_whitespace_secret_is_empty():
    assert _problems(_config(ddi_index_key="   ")) == {("DDI_INDEX_KEY", "empty")}


def test_placeholder_secret_is_rejected():
    placeholder = "x" * 40
    assert _problems(_config(ddi_data_kek=placeholder), frozenset({placeholder})) == {
        ("DDI_DATA_KEK", "placeholder")
    }


def test_change_me_prefix_is_a_placeholder():
    assert _problems(_config(secret_key="change_me_" + "a" * 40)) == {("SECRET_KEY", "placeholder")}


def test_short_generated_secret_fails_but_short_provider_key_does_not():
    assert _problems(_config(ddi_signing_key="g" * 31, anthropic_api_key="abc")) == {
        ("DDI_SIGNING_KEY", "too_short")
    }


def test_database_password_rules():
    assert _problems(_config(db_password=None)) == {(DATABASE_PASSWORD_SETTING, "missing")}
    assert _problems(_config(db_password="short")) == {(DATABASE_PASSWORD_SETTING, "too_short")}
    # dev default is always a placeholder, even with no example files
    assert _problems(_config(db_password="ddi_ai_dev_password")) == {(DATABASE_PASSWORD_SETTING, "placeholder")}


def test_stripe_keys_only_required_for_stripe_billing():
    assert _problems(_config(stripe_secret_key=None, billing="fake")) == set()
    assert ("STRIPE_SECRET_KEY", "missing") in _problems(_config(stripe_secret_key=None))


def test_unused_provider_keys_are_not_required():
    # openai / cartesia are not routed to, so their absence is fine
    config = _config()
    assert getattr(config.secrets, "openai_api_key", None) is None
    assert _problems(config) == set()


def test_secret_absent_from_schema_is_missing():
    config = _config()
    del config.secrets.ddi_data_kek  # schema without the field yet
    assert _problems(config) == {("DDI_DATA_KEK", "missing")}


def test_messages_never_contain_values():
    short = "tiny-secret-value"
    problems = check_production_secrets(_config(jwt_secret=short), placeholders=NO_PLACEHOLDERS)
    assert problems == [SecretProblem("JWT_SECRET", "too_short")]
    assert short not in problems[0].message
    assert "JWT_SECRET" in str(problems[0])


def test_settings_wrapper_is_accepted():
    settings = SimpleNamespace(config=_config(jwt_secret=None))
    assert _problems(settings) == {("JWT_SECRET", "missing")}


def test_enforce_or_exit_prints_names_not_values():
    bad = "short-kek"
    out = io.StringIO()
    with pytest.raises(SystemExit) as exc:
        enforce_or_exit(_config(ddi_data_kek=bad, jwt_secret=None), stream=out, placeholders=NO_PLACEHOLDERS)
    assert exc.value.code != 0
    text = out.getvalue()
    assert "DDI_DATA_KEK" in text and "JWT_SECRET" in text
    assert bad not in text


def test_enforce_or_exit_passes_and_skips_non_prod():
    enforce_or_exit(_config(), stream=io.StringIO(), placeholders=NO_PLACEHOLDERS)
    enforce_or_exit(_config(profile="dev", jwt_secret=None), stream=io.StringIO(), placeholders=NO_PLACEHOLDERS)


def test_parse_example_env():
    text = "\n".join(
        [
            "# comment without assignment",
            "SECRET_KEY=change_me_to_a_long_random_string",
            "EMPTY=",
            "# OPENAI_API_KEY=sk-example",
            'QUOTED="quoted value"',
            "INLINE=abc # trailing comment",
            "DATABASE_URL=postgresql://u:example_pw@h:5432/db",
        ]
    )
    assert parse_example_env(text) == {
        "change_me_to_a_long_random_string",
        "sk-example",
        "quoted value",
        "abc",
        "postgresql://u:example_pw@h:5432/db",
        "example_pw",
    }


def test_load_placeholders_reads_env_example_files(tmp_path: Path):
    (tmp_path / ".env.example").write_text("JWT_SECRET=" + "e" * 40 + "\n", "utf-8")
    (tmp_path / ".env.production.example").write_text("DDI_DATA_KEK=prod_placeholder\n", "utf-8")
    (tmp_path / ".env").write_text("JWT_SECRET=real\n", "utf-8")  # not an example file
    placeholders = load_placeholders([tmp_path])
    assert placeholders == {"e" * 40, "prod_placeholder"}
    assert _problems(_config(jwt_secret="e" * 40), placeholders) == {("JWT_SECRET", "placeholder")}


def test_repo_example_placeholders_are_rejected():
    placeholders = load_placeholders([REPO_ROOT])
    assert "ddi_ai_dev_password" in placeholders


def test_real_app_config():
    from ddi_ai.config.loader import load_config

    env = {
        "SECRET_KEY": "s" * 40,
        "DATABASE_URL": f"postgresql://ddi_ai:{DB_PASSWORD}@db.internal:5432/ddi_ai",
    }
    config = load_config("prod", env=env, strict=False)
    names = {p.setting for p in check_production_secrets(config, placeholders=NO_PLACEHOLDERS)}
    assert "JWT_SECRET" in names
    assert "SECRET_KEY" not in names
    assert DATABASE_PASSWORD_SETTING not in names
