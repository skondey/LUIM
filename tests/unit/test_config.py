"""Unit tests for the YAML + profile + env configuration loader.

Every test passes ``env`` explicitly, so the real ``.env`` and ``os.environ``
are never read.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ddi_ai.config.loader import (
    PROFILES,
    ConfigError,
    deep_merge,
    load_config,
    main,
    masked_dump,
    render_masked,
)
from ddi_ai.config.settings import Settings

REPO_CONFIG = Path(__file__).resolve().parents[2] / "config"
STRONG_KEY = "k" * 40
PROD_DB = "postgresql://ddi_ai:Str0ng-prod-pw@db.internal:5432/ddi_ai"
PROD_ENV = {"SECRET_KEY": STRONG_KEY, "DATABASE_URL": PROD_DB}


def _write_config(tmp_path: Path, base: dict, profile: dict | None = None) -> Path:
    """Copy the repo base.yaml, deep-merge `base` into it, write profile overlay."""
    root = tmp_path / "config"
    (root / "profiles").mkdir(parents=True)
    data = deep_merge(yaml.safe_load((REPO_CONFIG / "base.yaml").read_text("utf-8")), base)
    (root / "base.yaml").write_text(yaml.safe_dump(data), "utf-8")
    for name in PROFILES:
        overlay = profile if (profile is not None and name == "dev") else {}
        (root / "profiles" / f"{name}.yaml").write_text(yaml.safe_dump(overlay), "utf-8")
    return root


# ------------------------------------------------------------- merge order


@pytest.mark.parametrize("profile", ["dev", "test"])
def test_all_non_prod_profiles_load(profile):
    cfg = load_config(profile, env={})
    assert cfg.profile == profile
    assert cfg.voice.quality.min_speaker_similarity == 0.80
    assert cfg.voice.quality.max_wer == 0.03
    assert cfg.voice.quality.target_lufs == -16
    assert cfg.voice.quality.max_true_peak_db == -1.0
    assert (cfg.video.width, cfg.video.height, cfg.video.fps) == (1920, 1080, 30)
    assert cfg.sandbox.network_enabled is False
    assert cfg.modes.allowed == ["auto", "review", "plan-only"]


def test_prod_profile_loads_with_valid_secrets():
    cfg = load_config("prod", env=PROD_ENV)
    assert cfg.profile == "prod"
    assert cfg.app.environment == "production"
    assert cfg.secrets.secret_key.get_secret_value() == STRONG_KEY


def test_profile_overlay_beats_base():
    dev = load_config("dev", env={})
    test = load_config("test", env={})
    assert dev.modes.default == "review"  # from base
    assert test.modes.default == "plan-only"  # test overlay
    assert test.budget.per_run_ceiling_usd == 1.0
    assert dev.voice.fallback_chain == test.voice.fallback_chain  # untouched -> base


def test_profile_overlay_deep_merges(tmp_path):
    root = _write_config(tmp_path, {}, profile={"voice": {"quality": {"max_wer": 0.05}}})
    cfg = load_config("dev", env={}, config_dir=root)
    assert cfg.voice.quality.max_wer == 0.05
    assert cfg.voice.quality.min_speaker_similarity == 0.80  # sibling preserved


def test_profile_selection_from_env():
    assert load_config(env={"DDI_PROFILE": "test"}).profile == "test"
    assert load_config(env={"ENVIRONMENT": "testing"}).profile == "test"
    assert load_config(env={}).profile == "dev"
    # DDI_PROFILE wins over ENVIRONMENT
    assert load_config(env={"DDI_PROFILE": "test", "ENVIRONMENT": "development"}).profile == "test"
    with pytest.raises(ConfigError, match="unknown profile"):
        load_config(env={"DDI_PROFILE": "staging"})


def test_env_beats_yaml_and_overrides_beat_env():
    env = {"DATABASE_URL": "postgresql://u:p@10.0.0.5:5432/x", "LOG_LEVEL": "error"}
    cfg = load_config("dev", env=env)
    assert cfg.database.url == env["DATABASE_URL"]
    assert cfg.app.log_level == "ERROR"

    cfg = load_config("dev", env=env, overrides={"app": {"log_level": "WARNING"}})
    assert cfg.app.log_level == "WARNING"


def test_nested_ddi_override_and_precedence_over_flat():
    env = {
        "DDI__VOICE__QUALITY__MAX_WER": "0.02",
        "DDI__SANDBOX__NETWORK_ENABLED": "true",
        "DDI__MODES__ALLOWED": "[review, plan-only]",
        "REDIS_URL": "redis://flat:6379/0",
        "DDI__REDIS__URL": "redis://nested:6379/1",
        "DDI__BUDGET__PER_RUN_CEILING_USD": "",  # empty -> ignored
    }
    cfg = load_config("dev", env=env)
    assert cfg.voice.quality.max_wer == 0.02
    assert cfg.voice.quality.min_speaker_similarity == 0.80
    assert cfg.sandbox.network_enabled is True
    assert cfg.modes.allowed == ["review", "plan-only"]
    assert cfg.redis.url == "redis://nested:6379/1"
    assert cfg.budget.per_run_ceiling_usd == 10.0


def test_empty_flat_env_values_ignored():
    cfg = load_config("dev", env={"ANTHROPIC_API_KEY": "", "DATABASE_URL": "  "})
    assert cfg.secrets.anthropic_api_key is None
    assert "127.0.0.1:15432" in cfg.database.url


# -------------------------------------------------------------- validation


def test_unknown_yaml_key_rejected(tmp_path):
    root = _write_config(tmp_path, {"voice": {"quality": {"max_werr": 0.1}}})
    with pytest.raises(ConfigError, match=r"voice\.quality\.max_werr"):
        load_config("dev", env={}, config_dir=root)


def test_unknown_env_override_rejected():
    with pytest.raises(ConfigError, match=r"sandbox\.cpus"):
        load_config("dev", env={"DDI__SANDBOX__CPUS": "4"})


def test_secrets_section_in_yaml_rejected(tmp_path):
    root = _write_config(tmp_path, {"secrets": {"secret_key": "x"}})
    with pytest.raises(ConfigError, match="secrets must come from environment"):
        load_config("dev", env={}, config_dir=root)


@pytest.mark.parametrize(
    "overrides, loc",
    [
        ({"voice": {"quality": {"min_speaker_similarity": 1.5}}}, "voice.quality.min_speaker_similarity"),
        ({"voice": {"quality": {"max_wer": -0.1}}}, "voice.quality.max_wer"),
        ({"voice": {"fallback_chain": []}}, "voice.fallback_chain"),
        ({"sandbox": {"ttl_seconds": 0}}, "sandbox.ttl_seconds"),
        ({"budget": {"per_run_ceiling_usd": 0}}, "budget.per_run_ceiling_usd"),
        ({"modes": {"default": "yolo"}}, "modes.default"),
        ({"modes": {"default": "auto", "allowed": ["review"]}}, "modes"),
        ({"video": {"resolution": "1080p"}}, "video.resolution"),
        ({"video": {"crf": 60}}, "video.crf"),
        ({"database": {"url": "mysql://u:p@h/db"}}, "database.url"),
    ],
)
def test_invalid_values_rejected(overrides, loc):
    with pytest.raises(ConfigError) as info:
        load_config("dev", env={}, overrides=overrides)
    assert loc in str(info.value)


def test_validation_error_does_not_echo_values():
    with pytest.raises(ConfigError) as info:
        load_config("dev", env={"DATABASE_URL": "mysql://u:hunter2-secret@h/db"})
    assert "hunter2-secret" not in str(info.value)


# ---------------------------------------------------------------- secrets


def test_secrets_masked_in_repr_and_show():
    env = {
        "ANTHROPIC_API_KEY": "sk-ant-supersecret",
        "SECRET_KEY": STRONG_KEY,
        "DATABASE_URL": "postgresql://ddi_ai:db-pass-123@127.0.0.1:15432/ddi_ai",
    }
    cfg = load_config("dev", env=env)
    assert cfg.secrets.anthropic_api_key.get_secret_value() == "sk-ant-supersecret"
    for text in (repr(cfg), str(cfg), render_masked(cfg), repr(Settings.from_config(cfg))):
        assert "sk-ant-supersecret" not in text
        assert STRONG_KEY not in text
        assert "db-pass-123" not in text
    dumped = masked_dump(cfg)
    assert dumped["database"]["url"] == "postgresql://ddi_ai:***@127.0.0.1:15432/ddi_ai"
    assert dumped["secrets"]["anthropic_api_key"] == "**********"


def test_cli_show_masks_secrets(capsys):
    env = {"ANTHROPIC_API_KEY": "sk-ant-cli-secret", "DATABASE_URL": "postgresql://u:cli-pw@h:1/d"}
    assert main(["--show", "--profile", "dev"], env=env) == 0
    out = capsys.readouterr().out
    assert "sk-ant-cli-secret" not in out and "cli-pw" not in out
    assert "postgresql://u:***@h:1/d" in out


# ------------------------------------------------------------ strict/prod


def test_prod_strict_fails_without_secrets():
    with pytest.raises(ConfigError) as info:
        load_config("prod", env={})
    msg = str(info.value)
    assert "SECRET_KEY is not set" in msg
    assert "development default password" in msg


@pytest.mark.parametrize(
    "secret, expected",
    [("change_me_to_a_long_random_string_xxxxxxx", "placeholder"), ("short", "shorter than")],
)
def test_prod_strict_rejects_weak_secret_key(secret, expected):
    with pytest.raises(ConfigError, match=expected):
        load_config("prod", env={"SECRET_KEY": secret, "DATABASE_URL": PROD_DB})


def test_dind_enabled_in_dev_only():
    assert load_config("dev", env={}).sandbox.allow_dind is True
    assert load_config("test", env={}).sandbox.allow_dind is False
    assert load_config("prod", env=PROD_ENV).sandbox.allow_dind is False


def test_prod_strict_refuses_dind_without_dedicated_host():
    with pytest.raises(ConfigError, match="dind_dedicated_host"):
        load_config("prod", env=PROD_ENV, overrides={"sandbox": {"allow_dind": True}})


def test_prod_strict_allows_dind_on_dedicated_host():
    cfg = load_config(
        "prod", env=PROD_ENV, overrides={"sandbox": {"allow_dind": True, "dind_dedicated_host": True}}
    )
    assert cfg.sandbox.allow_dind is True and cfg.strict_problems() == []


def test_strict_can_be_disabled_or_forced():
    assert load_config("prod", env={}, strict=False).profile == "prod"
    with pytest.raises(ConfigError, match="strict checks failed"):
        load_config("dev", env={}, strict=True)


def test_cli_validate_all_profiles_passes_and_warns_for_prod(capsys):
    assert main(["--validate"], env={}) == 0
    out = capsys.readouterr().out
    for name in PROFILES:
        assert f"[OK]   {name}" in out
    assert "SECRET_KEY is not set" in out
    assert "All 3 profile(s) valid." in out


def test_cli_validate_strict(capsys):
    assert main(["--validate", "--strict", "--profile", "prod"], env={}) == 1
    assert "[FAIL] prod" in capsys.readouterr().out
    assert main(["--validate", "--strict", "--profile", "prod"], env=PROD_ENV) == 0


# -------------------------------------------------------- backward compat


def test_settings_view_matches_config():
    cfg = load_config("dev", env={"STORAGE_PATH": "./elsewhere", "ENVIRONMENT": "development"})
    s = Settings.from_config(cfg)
    assert s.database_url == cfg.database.url
    assert s.redis_url == cfg.redis.url
    assert s.storage_backend == "local"
    assert s.storage_path == Path("./elsewhere")
    assert s.environment == "development"
    assert s.config is cfg
