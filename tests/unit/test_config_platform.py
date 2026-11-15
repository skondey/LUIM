"""Platform configuration sections and secrets (paid-access-security-and-assistant task 1.2).

Covers the auth / access / email / billing / assistant / retention / legal /
analytics / alerts / security sections, the new secrets, the dev stubs and the
prod-profile refusal when OPERATOR settings are missing. Every test passes
``env`` explicitly, so the real ``.env`` and ``os.environ`` are never read.
"""

from __future__ import annotations

import copy
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from ddi_ai.config.loader import PROFILES, ConfigError, deep_merge, load_config, masked_dump, render_masked
from ddi_ai.config.schema import ASSISTANT_ACTIONS, RAW_VOICE_AFTER_MODEL
from ddi_ai.security.secrets_check import check_production_secrets

REPO_CONFIG = Path(__file__).resolve().parents[2] / "config"
FIXTURE_KB = Path(__file__).resolve().parents[1] / "fixtures" / "knowledge_base"
PROD_SECRETS = {
    "SECRET_KEY": "k" * 40,
    "DATABASE_URL": "postgresql://ddi_ai:Str0ng-prod-pw@db.internal:5432/ddi_ai",
}
NEW_SECTIONS = ("auth", "access", "email", "billing", "assistant", "retention", "legal", "analytics", "alerts", "security")

# Every OPERATOR value set, as an operator would in a prod overlay.
OPERATOR = {
    "app": {"public_base_url": "https://learn.example.com/"},
    "email": {"smtp_host": "smtp.example.com", "smtp_port": 587, "from_address": "no-reply@example.com"},
    "billing": {
        "usd_per_credit": 0.01,
        "monthly_caps_usd": {"per_user": 25, "platform": "500.00"},
        "plans": [{"id": "monthly", "type": "subscription", "name": "Monthly", "price": "19.00", "currency": "USD"}],
    },
    "legal": {
        "documents": [
            {"type": t, "version": 1, "effective_date": "2026-01-01", "path": f"legal/{t}.md"}
            for t in ("terms", "privacy", "cookies")
        ]
    },
    "security": {"cors_origins": ["https://learn.example.com"]},
    "assistant": {"support": {"email": "support@example.com"}, "knowledge_base_dir": str(FIXTURE_KB)},
    "retention": {"financial_records": 61320},
}


def _without(path: tuple[str, ...]) -> dict:
    data = copy.deepcopy(OPERATOR)
    node = data
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = None
    return data


# ----------------------------------------------------------------- defaults


def test_platform_defaults_from_base_yaml():
    cfg = load_config("test", env={})
    assert (cfg.auth.lockout_threshold, cfg.auth.mail_rate_limit_per_hour) == (5, 5)
    assert (cfg.auth.verification_ttl_hours, cfg.auth.reset_ttl_minutes) == (24, 60)
    assert cfg.auth.endpoint_rate_limit_per_minute == 10
    assert cfg.auth.breach_check.enabled is True and cfg.auth.breach_check.timeout_s == 3
    assert (cfg.auth.session.access_minutes, cfg.auth.session.absolute_days, cfg.auth.session.idle_hours) == (15, 7, 24)
    assert cfg.access.signed_url_ttl_minutes == 10
    assert cfg.billing.provider == "stripe" and cfg.billing.webhook_tolerance_s == 300
    assert (cfg.billing.checkout_timeout_s, cfg.billing.run_approval_window_hours) == (10, 24)
    a = cfg.assistant
    assert a.enabled is True and (a.max_message_chars, a.max_actions) == (2000, 3)
    assert tuple(a.actions) == ASSISTANT_ACTIONS
    assert (a.rate_limits.user_per_min, a.rate_limits.user_per_day) == (10, 200)
    assert (a.rate_limits.anon_per_min, a.rate_limits.anon_per_day) == (5, 50)
    assert (a.caps_usd.user_day, a.caps_usd.anon_ip_day, a.caps_usd.platform_month) == (
        Decimal("0.50"), Decimal("0.10"), Decimal("100.00"),
    )
    assert isinstance(a.caps_usd.user_day, Decimal)
    assert a.knowledge_base_dir == "knowledge_base" and a.support.form_enabled is True
    r = cfg.retention
    assert (r.unverified_accounts, r.assistant_conversations, r.ratelimit_ip, r.audit_log) == (168, 720, 24, 8760)
    assert r.raw_voice_uploads == RAW_VOICE_AFTER_MODEL
    assert cfg.analytics.enabled is False
    al = cfg.alerts
    assert (al.failed_signins_platform_5m, al.failed_signins_account_5m) == (50, 10)
    assert (al.exports_platform_1h, al.webhook_sig_failures_15m) == (5, 10)
    assert (cfg.security.max_body_mb, cfg.security.voice_upload_max_mb) == (1, 200)


def test_operator_values_have_no_default():
    cfg = load_config("test", env={})
    assert cfg.app.public_base_url is None
    assert (cfg.email.smtp_host, cfg.email.smtp_port, cfg.email.from_address) == (None, None, None)
    assert cfg.billing.usd_per_credit is None and cfg.billing.plans is None
    assert cfg.billing.monthly_caps_usd.per_user is None and cfg.billing.monthly_caps_usd.platform is None
    assert cfg.legal.documents is None and cfg.security.cors_origins is None
    assert cfg.assistant.support.email is None and cfg.retention.financial_records is None
    assert cfg.auth.bootstrap_admin_email is None


def test_schema_defaults_match_base_yaml(tmp_path):
    base = yaml.safe_load((REPO_CONFIG / "base.yaml").read_text("utf-8"))
    for key in NEW_SECTIONS:
        base.pop(key)
    base["app"].pop("public_base_url")
    root = tmp_path / "config"
    (root / "profiles").mkdir(parents=True)
    (root / "base.yaml").write_text(yaml.safe_dump(base), "utf-8")
    for name in PROFILES:
        (root / "profiles" / f"{name}.yaml").write_text("{}", "utf-8")
    bare = load_config("test", env={}, config_dir=root)
    full = load_config("test", env={})
    for key in NEW_SECTIONS:
        assert getattr(bare, key) == getattr(full, key), key


def test_dev_profile_stubs():
    cfg = load_config("dev", env={})
    assert cfg.billing.provider == "fake"
    assert (cfg.email.smtp_host, cfg.email.smtp_port) == ("127.0.0.1", 1025)
    assert cfg.billing.usd_per_credit == Decimal("0.01")
    assert [p["id"] for p in cfg.billing.plans] == ["dev-docker", "dev-monthly", "dev-credits-1000"]
    assert sorted(d.type for d in cfg.legal.documents) == ["cookies", "privacy", "terms"]
    assert cfg.security.cors_origins == ["http://localhost:5173"]
    assert cfg.app.public_base_url == "http://localhost:5173"
    assert cfg.app.log_level == "DEBUG"  # dev app section kept alongside the stub
    assert cfg.retention.financial_records == 61320


# --------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "overrides, expected",
    [
        ({"auth": {"lockout_threshold": 2}}, "auth.lockout_threshold must be a whole number from 3 to 20 inclusive"),
        ({"auth": {"lockout_threshold": 21}}, "auth.lockout_threshold must be a whole number from 3 to 20 inclusive"),
        (
            {"auth": {"mail_rate_limit_per_hour": 21}},
            "auth.mail_rate_limit_per_hour must be a whole number from 1 to 20 inclusive",
        ),
        (
            {"auth": {"mail_rate_limit_per_hour": 0}},
            "auth.mail_rate_limit_per_hour must be a whole number from 1 to 20 inclusive",
        ),
        (
            {"access": {"signed_url_ttl_minutes": 61}},
            "access.signed_url_ttl_minutes must be a whole number from 1 to 60 inclusive",
        ),
        (
            {"billing": {"webhook_tolerance_s": 59}},
            "billing.webhook_tolerance_s must be a whole number from 60 s to 600 s inclusive",
        ),
        (
            {"billing": {"webhook_tolerance_s": 601}},
            "billing.webhook_tolerance_s must be a whole number from 60 s to 600 s inclusive",
        ),
        (
            {"assistant": {"max_message_chars": 99}},
            "assistant.max_message_chars must be a whole number from 100 to 10000 inclusive",
        ),
        (
            {"assistant": {"max_message_chars": 10001}},
            "assistant.max_message_chars must be a whole number from 100 to 10000 inclusive",
        ),
        (
            {"retention": {"audit_log": 87601}},
            "retention.audit_log must be a whole number from 1 h to 87600 h inclusive",
        ),
        (
            {"retention": {"ratelimit_ip": 1.5}},
            "retention.ratelimit_ip must be a whole number from 1 h to 87600 h inclusive",
        ),
        (
            {"retention": {"unverified_accounts": None}},
            "retention.unverified_accounts must be a whole number from 1 h to 87600 h inclusive",
        ),
        (
            {"retention": {"financial_records": 0}},
            "retention.financial_records must be a whole number from 1 h to 87600 h inclusive",
        ),
        (
            {"retention": {"raw_voice_uploads": "forever"}},
            "retention.raw_voice_uploads must be after_model_built or a whole number from 1 h to 87600 h inclusive",
        ),
        (
            {"assistant": {"caps_usd": {"user_day": -0.01}}},
            "assistant.caps_usd.user_day must be a number from 0 USD to 100000 USD inclusive",
        ),
        (
            {"assistant": {"caps_usd": {"platform_month": 100000.01}}},
            "assistant.caps_usd.platform_month must be a number from 0 USD to 100000 USD inclusive",
        ),
        (
            {"billing": {"monthly_caps_usd": {"per_user": "lots"}}},
            "billing.monthly_caps_usd.per_user must be a number from 0 USD to 100000 USD inclusive",
        ),
        (
            {"billing": {"usd_per_credit": 0}},
            "billing.usd_per_credit must be a number greater than 0 USD and at most 100000 USD",
        ),
        ({"email": {"smtp_port": 70000}}, "email.smtp_port must be a whole number from 1 to 65535 inclusive"),
        ({"email": {"from_address": "not-an-email"}}, "email.from_address must be an email address"),
        ({"assistant": {"support": {"email": "a@b"}}}, "assistant.support.email must be an email address"),
        ({"app": {"public_base_url": "ftp://learn.example.com"}}, "app.public_base_url must be an http(s) URL"),
        ({"security": {"cors_origins": ["*"]}}, "security.cors_origins entries must be exact origins"),
        ({"security": {"cors_origins": ["https://app.example.com/"]}}, "security.cors_origins entries must be exact origins"),
        ({"security": {"cors_origins": ["https://app.example.com/x"]}}, "security.cors_origins entries must be exact origins"),
        ({"billing": {"provider": "paypal"}}, "billing.provider"),
        ({"assistant": {"actions": ["open_pricing", "delete_account"]}}, "assistant.actions"),
        ({"assistant": {"actions": ["open_pricing", "open_pricing"]}}, "assistant.actions entries must be unique"),
    ],
)
def test_range_and_format_errors_name_the_setting(overrides, expected):
    with pytest.raises(ConfigError) as info:
        load_config("test", env={}, overrides=overrides)
    assert expected in str(info.value)


def test_bounds_are_inclusive_and_money_is_exact():
    cfg = load_config(
        "test",
        env={},
        overrides={
            "auth": {"lockout_threshold": 20, "mail_rate_limit_per_hour": 1},
            "access": {"signed_url_ttl_minutes": 60},
            "billing": {"webhook_tolerance_s": 60, "usd_per_credit": 0.1, "monthly_caps_usd": {"per_user": 0}},
            "assistant": {"max_message_chars": 100, "caps_usd": {"user_day": 100000, "anon_ip_day": 0}},
            "retention": {"audit_log": 87600, "ratelimit_ip": 1, "raw_voice_uploads": 48},
        },
    )
    assert cfg.auth.lockout_threshold == 20 and cfg.access.signed_url_ttl_minutes == 60
    assert cfg.billing.usd_per_credit == Decimal("0.1")  # from the text, not the binary float
    assert cfg.billing.monthly_caps_usd.per_user == Decimal(0)
    assert cfg.assistant.caps_usd.anon_ip_day == Decimal(0)  # 0.00 disables, still valid
    assert cfg.retention.audit_log == 87600 and cfg.retention.raw_voice_uploads == 48


def test_legal_documents_parse_and_reject_duplicates():
    cfg = load_config("test", env={}, overrides={"legal": OPERATOR["legal"]})
    terms = cfg.legal.documents[0]
    assert terms.version == "1" and terms.effective_date.isoformat() == "2026-01-01"
    assert terms.requires_reacceptance is False
    dup = {"type": "terms", "version": "1", "effective_date": "2026-02-01", "path": "legal/terms-b.md"}
    with pytest.raises(ConfigError, match=r"legal\.documents may list each \(type, version\) only once"):
        load_config("test", env={}, overrides={"legal": {"documents": [*OPERATOR["legal"]["documents"], dup]}})


def test_new_secrets_from_env_are_masked():
    env = {
        "STRIPE_SECRET_KEY": "sk_test_value_123",
        "STRIPE_WEBHOOK_SECRET": "whsec_value_456",
        "SMTP_USERNAME": "mailer-user",
        "SMTP_PASSWORD": "mailer-pass-789",
        "DDI_DATA_KEK": "d" * 40,
        "DDI_INDEX_KEY": "i" * 40,
        "BOOTSTRAP_ADMIN_PASSWORD": "bootstrap-pass-000",
        "ASSISTANT_EVAL_API_KEY": "eval-key-111",
    }
    cfg = load_config("test", env=env)
    s = cfg.secrets
    assert s.stripe_secret_key.get_secret_value() == env["STRIPE_SECRET_KEY"]
    assert s.stripe_webhook_secret.get_secret_value() == env["STRIPE_WEBHOOK_SECRET"]
    assert s.smtp_username.get_secret_value() == env["SMTP_USERNAME"]
    assert s.smtp_password.get_secret_value() == env["SMTP_PASSWORD"]
    assert s.ddi_data_kek.get_secret_value() == env["DDI_DATA_KEK"]
    assert s.ddi_index_key.get_secret_value() == env["DDI_INDEX_KEY"]
    assert s.bootstrap_admin_password.get_secret_value() == env["BOOTSTRAP_ADMIN_PASSWORD"]
    assert s.assistant_eval_api_key.get_secret_value() == env["ASSISTANT_EVAL_API_KEY"]
    text = repr(cfg) + render_masked(cfg)
    for value in env.values():
        assert value not in text
    assert masked_dump(cfg)["secrets"]["stripe_secret_key"] == "**********"


def test_optional_secrets_default_to_none():
    s = load_config("test", env={}).secrets
    assert s.bootstrap_admin_password is None and s.assistant_eval_api_key is None


# --------------------------------------------------------- prod / operator


def test_prod_loads_when_every_operator_value_is_set():
    cfg = load_config("prod", env=PROD_SECRETS, overrides=OPERATOR)
    assert cfg.strict_problems() == []
    assert cfg.app.public_base_url == "https://learn.example.com"  # trailing slash dropped
    assert cfg.billing.monthly_caps_usd.platform == Decimal("500.00")


def test_prod_refuses_to_start_without_operator_values_and_names_them(tmp_path):
    empty_kb = {"assistant": {"knowledge_base_dir": str(tmp_path / "kb")}}
    with pytest.raises(ConfigError) as info:
        load_config("prod", env=PROD_SECRETS, overrides=empty_kb)
    msg = str(info.value)
    assert "strict checks failed" in msg
    for setting in (
        "app.public_base_url",
        "email.smtp_host",
        "email.smtp_port",
        "email.from_address",
        "billing.usd_per_credit",
        "billing.monthly_caps_usd.per_user",
        "billing.monthly_caps_usd.platform",
        "billing.plans",
        "legal.documents",
        "security.cors_origins",
        "assistant.support.email",
        "retention.financial_records",
    ):
        assert f"{setting} is not set" in msg
    assert "assistant.knowledge_base_dir has no Knowledge_Base content" in msg


def test_non_strict_prod_load_still_succeeds():
    cfg = load_config("prod", env=PROD_SECRETS, strict=False)
    assert cfg.profile == "prod" and cfg.billing.plans is None
    assert "billing.plans is not set (operator-supplied value, no default)" in cfg.strict_problems()


@pytest.mark.parametrize(
    "path, setting",
    [
        (("email", "smtp_host"), "email.smtp_host"),
        (("billing", "usd_per_credit"), "billing.usd_per_credit"),
        (("billing", "monthly_caps_usd", "platform"), "billing.monthly_caps_usd.platform"),
        (("legal", "documents"), "legal.documents"),
        (("security", "cors_origins"), "security.cors_origins"),
        (("assistant", "support", "email"), "assistant.support.email"),
        (("retention", "financial_records"), "retention.financial_records"),
    ],
)
def test_each_missing_operator_value_is_named_alone(path, setting):
    cfg = load_config("prod", env=PROD_SECRETS, overrides=_without(path), strict=False)
    assert cfg.strict_problems() == [f"{setting} is not set (operator-supplied value, no default)"]


def test_empty_plan_list_is_an_explicit_choice():
    data = deep_merge(OPERATOR, {"billing": {"plans": []}})
    assert load_config("prod", env=PROD_SECRETS, overrides=data).billing.plans == []


def test_empty_cors_list_counts_as_missing():
    data = deep_merge(OPERATOR, {"security": {"cors_origins": []}})
    cfg = load_config("prod", env=PROD_SECRETS, overrides=data, strict=False)
    assert cfg.strict_problems() == ["security.cors_origins is not set (operator-supplied value, no default)"]


def test_legal_documents_must_cover_all_three_types():
    docs = [d for d in OPERATOR["legal"]["documents"] if d["type"] != "cookies"]
    data = deep_merge(OPERATOR, {"legal": {"documents": docs}})
    cfg = load_config("prod", env=PROD_SECRETS, overrides=data, strict=False)
    assert cfg.strict_problems() == ["legal.documents has no cookies document (Req 22.10)"]


@pytest.mark.parametrize("files", [[], ["README.md"]])
def test_knowledge_base_without_content_is_refused(tmp_path, files):
    for name in files:
        (tmp_path / name).write_text("# format notes\n", "utf-8")
    data = deep_merge(OPERATOR, {"assistant": {"knowledge_base_dir": str(tmp_path)}})
    cfg = load_config("prod", env=PROD_SECRETS, overrides=data, strict=False)
    assert len(cfg.strict_problems()) == 1
    assert cfg.strict_problems()[0].startswith("assistant.knowledge_base_dir has no Knowledge_Base content")
    (tmp_path / "faq.md").write_text("---\nid: faq\ntitle: FAQ\n---\nAnswers.\n", "utf-8")
    assert cfg.strict_problems() == []


def test_knowledge_base_not_required_when_assistant_disabled(tmp_path):
    data = deep_merge(OPERATOR, {"assistant": {"enabled": False, "knowledge_base_dir": str(tmp_path / "none")}})
    assert load_config("prod", env=PROD_SECRETS, overrides=data).assistant.enabled is False


def test_fake_billing_provider_refused_in_prod():
    data = deep_merge(OPERATOR, {"billing": {"provider": "fake"}})
    with pytest.raises(ConfigError, match="billing.provider 'fake' is a development stub"):
        load_config("prod", env=PROD_SECRETS, overrides=data)


def test_mail_tls_is_required_by_default_and_off_only_in_dev():
    assert load_config("prod", env=PROD_SECRETS, overrides=OPERATOR).email.require_tls is True
    assert load_config("dev", env={}).email.require_tls is False


def test_mail_tls_off_refused_in_prod():
    data = deep_merge(OPERATOR, {"email": {"require_tls": False}})
    with pytest.raises(ConfigError, match="email.require_tls is false"):
        load_config("prod", env=PROD_SECRETS, overrides=data)


def test_smtp_mailer_takes_require_tls_from_config():
    from ddi_ai.accounts.mailer import SmtpMailer

    assert SmtpMailer.from_config(load_config("dev", env={})).require_tls is False
    assert SmtpMailer.from_config(load_config("prod", env=PROD_SECRETS, overrides=OPERATOR)).require_tls is True


def test_operator_problems_do_not_echo_values():
    data = deep_merge(OPERATOR, {"legal": {"documents": None}})
    with pytest.raises(ConfigError) as info:
        load_config("prod", env=PROD_SECRETS, overrides=data)
    msg = str(info.value)
    assert "support@example.com" not in msg and "smtp.example.com" not in msg


def test_secret_check_sees_new_secret_fields():
    env = {
        **PROD_SECRETS,
        "JWT_SECRET": "j" * 40,
        "DDI_SIGNING_KEY": "g" * 40,
        "DDI_DATA_KEK": "d" * 40,
        "DDI_INDEX_KEY": "x" * 40,
        "STRIPE_SECRET_KEY": "sk_live_" + "s" * 24,
        "STRIPE_WEBHOOK_SECRET": "whsec_" + "w" * 24,
    }
    cfg = load_config("prod", env=env, overrides=OPERATOR)
    names = {p.setting for p in check_production_secrets(cfg, placeholders=frozenset())}
    assert names.isdisjoint(
        {"JWT_SECRET", "DDI_DATA_KEK", "DDI_INDEX_KEY", "DDI_SIGNING_KEY", "STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET"}
    )
    # Without the Stripe keys they are reported while billing.provider is stripe.
    no_stripe = {k: v for k, v in env.items() if not k.startswith("STRIPE_")}
    cfg = load_config("prod", env=no_stripe, overrides=OPERATOR)
    names = {p.setting for p in check_production_secrets(cfg, placeholders=frozenset())}
    assert {"STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET"} <= names
