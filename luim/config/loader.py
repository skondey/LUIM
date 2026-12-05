"""Load, merge, and validate LUIM configuration.

Merge order (lowest -> highest priority):

1. ``config/base.yaml``                 shared defaults for every component
2. ``config/profiles/<profile>.yaml``   dev / test / prod overlay
3. environment (``os.environ`` over ``.env``), read under the LUIM_ names. Each ``DDI_``
   name is still read as a fallback (see :mod:`luim.config.env_names`):
   a. well-known flat variables (``DATABASE_URL``, ``REDIS_URL``, API keys, ...)
   b. nested ``LUIM__SECTION__KEY=value`` overrides (beat the flat variables)
4. ``overrides`` passed to :func:`load_config`

Profile: ``profile`` argument, else ``LUIM_PROFILE``, else ``LUIM_DEFAULT_PROFILE``, else
``ENVIRONMENT`` (``development`` -> dev, ...), else ``dev``.

Strict mode adds production-readiness checks (:meth:`AppConfig.strict_problems`).
It defaults to on for the prod profile only.

CLI::

    python -m luim.config.loader --validate [--profile X] [--strict] [--show]
"""

from __future__ import annotations

import argparse
import copy
import logging
import os
import sys
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import dotenv_values
from pydantic import ValidationError

from luim.config.env_names import canonicalise, log_notices
from luim.config.schema import AppConfig
from luim.utils.urls import mask_url

logger = logging.getLogger(__name__)

PROFILES: tuple[str, ...] = ("dev", "test", "prod")
PROFILE_ALIASES: dict[str, str] = {
    "dev": "dev",
    "development": "dev",
    "local": "dev",
    "test": "test",
    "testing": "test",
    "ci": "test",
    "prod": "prod",
    "production": "prod",
}
ENV_PREFIX = "LUIM__"
ENV_SEPARATOR = "__"

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"

# Flat env vars kept for compatibility with .env / docker-compose / the old Settings.
FLAT_ENV_MAP: dict[str, tuple[str, ...]] = {
    "ENVIRONMENT": ("app", "environment"),
    "PUBLIC_BASE_URL": ("app", "public_base_url"),
    "LOG_LEVEL": ("app", "log_level"),
    "DATABASE_URL": ("database", "url"),
    "REDIS_URL": ("redis", "url"),
    "STORAGE_BACKEND": ("storage", "backend"),
    "STORAGE_PATH": ("storage", "path"),
    "S3_ENDPOINT": ("storage", "s3", "endpoint"),
    "S3_BUCKET": ("storage", "s3", "bucket"),
    "S3_REGION": ("storage", "s3", "region"),
    "ANTHROPIC_API_KEY": ("secrets", "anthropic_api_key"),
    "ANTHROPIC_WORKSPACE_ID": ("secrets", "anthropic_workspace_id"),
    "OPENAI_API_KEY": ("secrets", "openai_api_key"),
    "AZURE_API_KEY": ("secrets", "azure_api_key"),
    "AZURE_API_BASE": ("llm", "azure", "api_base"),
    "AZURE_API_VERSION": ("llm", "azure", "api_version"),
    "ELEVENLABS_API_KEY": ("secrets", "elevenlabs_api_key"),
    "CARTESIA_API_KEY": ("secrets", "cartesia_api_key"),
    "BRAVE_SEARCH_API_KEY": ("secrets", "brave_search_api_key"),
    "S3_ACCESS_KEY": ("secrets", "s3_access_key"),
    "S3_SECRET_KEY": ("secrets", "s3_secret_key"),
    "SECRET_KEY": ("secrets", "secret_key"),
    "REPLICATE_API_TOKEN": ("secrets", "replicate_api_token"),
    "LUIM_SIGNING_KEY": ("secrets", "ddi_signing_key"),
    "LUIM_WEBHOOK_SECRET": ("secrets", "ddi_webhook_secret"),
    "SLACK_WEBHOOK_URL": ("secrets", "slack_webhook_url"),
    "JWT_SECRET": ("secrets", "jwt_secret"),  # API auth (task 28.2)
    "CORS_ORIGINS": ("security", "cors_origins"),
    "COOKIE_SAMESITE": ("security", "cookie_samesite"),
    # Paid access platform secrets (paid-access-security-and-assistant task 1.2).
    "STRIPE_SECRET_KEY": ("secrets", "stripe_secret_key"),
    "STRIPE_WEBHOOK_SECRET": ("secrets", "stripe_webhook_secret"),
    "SMTP_USERNAME": ("secrets", "smtp_username"),
    "SMTP_PASSWORD": ("secrets", "smtp_password"),
    "LUIM_DATA_KEK": ("secrets", "ddi_data_kek"),
    "LUIM_INDEX_KEY": ("secrets", "ddi_index_key"),
    "BOOTSTRAP_ADMIN_PASSWORD": ("secrets", "bootstrap_admin_password"),
    "ASSISTANT_EVAL_API_KEY": ("secrets", "assistant_eval_api_key"),
}


class ConfigError(Exception):
    """Configuration could not be loaded or is invalid.

    Messages list field paths and reasons but never the offending values,
    so a bad secret or URL can't leak into logs.
    """


# ------------------------------------------------------------------ helpers


def deep_merge(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    """Return a new dict: ``overlay`` merged into ``base``. Nested dicts merge, others replace."""
    result: dict[str, Any] = copy.deepcopy(dict(base))
    for key, value in overlay.items():
        if isinstance(value, Mapping) and isinstance(result.get(key), Mapping):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _set_path(target: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    node = target
    for part in path[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[path[-1]] = value


def _parse_env_value(raw: str) -> Any:
    """Parse ``LUIM__`` values as YAML scalars/lists (``true``, ``0.9``, ``[a, b]``)."""
    try:
        value = yaml.safe_load(raw)
    except yaml.YAMLError:
        return raw
    # Mappings are not supported via env; use nested keys instead.
    return raw if isinstance(value, dict) or value is None else value


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    try:
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {path}: {exc}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a mapping at the top level")
    for forbidden in ("secrets", "profile"):
        if forbidden in data:
            hint = (
                "secrets must come from environment variables / .env"
                if forbidden == "secrets"
                else "the profile is chosen by LUIM_PROFILE, not YAML"
            )
            raise ConfigError(f"{path}: top-level '{forbidden}' is not allowed ({hint})")
    return data


def read_environment(env_file: str | os.PathLike[str] | None = ".env") -> dict[str, str]:
    """``os.environ`` layered over the ``.env`` file (real env vars win)."""
    values: dict[str, str] = {}
    if env_file is not None and Path(env_file).is_file():
        values.update({k: v for k, v in dotenv_values(env_file).items() if v is not None})
    values.update(os.environ)
    return values


def env_layer(env: Mapping[str, str]) -> dict[str, Any]:
    """Build the env override dict: flat variables first, then ``LUIM__`` nested keys."""
    upper = {k.upper(): v for k, v in env.items()}
    layer: dict[str, Any] = {}
    for name, path in FLAT_ENV_MAP.items():
        value = upper.get(name)
        if value is not None and value.strip() != "":
            text = value.strip()
            if name == "CORS_ORIGINS":
                parsed = _parse_env_value(text)
                text = (
                    parsed
                    if isinstance(parsed, list)
                    else [item.strip() for item in text.split(",") if item.strip()]
                )
            _set_path(layer, path, text)
    nested = sorted((k, v) for k, v in upper.items() if k.startswith(ENV_PREFIX))
    for name, value in nested:
        parts = tuple(p.lower() for p in name[len(ENV_PREFIX):].split(ENV_SEPARATOR))
        if not parts or any(p == "" for p in parts):
            raise ConfigError(f"malformed override variable {name!r} (use LUIM__SECTION__KEY)")
        if parts[0] == "profile":
            raise ConfigError(f"{name}: set the profile with LUIM_PROFILE instead")
        if value.strip() == "":
            continue
        _set_path(layer, parts, _parse_env_value(value.strip()))
    return layer


def resolve_profile(profile: str | None, env: Mapping[str, str]) -> str:
    upper = {k.upper(): v for k, v in env.items()}
    for source, candidate in (
        ("profile argument", profile),
        ("LUIM_PROFILE", upper.get("LUIM_PROFILE")),
        ("LUIM_DEFAULT_PROFILE", upper.get("LUIM_DEFAULT_PROFILE")),
        ("ENVIRONMENT", upper.get("ENVIRONMENT")),
    ):
        if candidate is None or candidate.strip() == "":
            continue
        resolved = PROFILE_ALIASES.get(candidate.strip().lower())
        if resolved is None:
            raise ConfigError(
                f"unknown profile {candidate!r} from {source}; expected one of {list(PROFILE_ALIASES)}"
            )
        return resolved
    return "dev"


def _format_validation_error(exc: ValidationError) -> str:
    lines = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "<root>"
        lines.append(f"  - {loc}: {err['msg']}")
    return "invalid configuration:\n" + "\n".join(lines)


def _canonical_env(env: Mapping[str, str]) -> dict[str, str]:
    """Map every ``DDI_`` name to its LUIM name, then log each DDI_ notice once per process."""
    values, notices = canonicalise(env)
    log_notices(notices, logger)
    return values


# --------------------------------------------------------------------- API


def load_config(
    profile: str | None = None,
    overrides: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
    *,
    config_dir: str | os.PathLike[str] | None = None,
    env_file: str | os.PathLike[str] | None = ".env",
    strict: bool | None = None,
) -> AppConfig:
    """Load and validate the configuration.

    Args:
        profile: dev / test / prod (or an alias). Defaults from the environment.
        overrides: nested dict applied last.
        env: environment mapping. ``None`` means ``os.environ`` over ``env_file``.
            When given, it is used as-is and ``env_file`` is not read. ``DDI_`` names in it
            are canonicalised to LUIM names first.
        config_dir: directory holding ``base.yaml`` and ``profiles/``.
            Defaults to ``LUIM_CONFIG_DIR`` or the repo's ``config/``.
        env_file: dotenv file read when ``env`` is ``None``.
        strict: enforce production checks. ``None`` = on for prod only.
    """
    env_values = _canonical_env(dict(env) if env is not None else read_environment(env_file))
    resolved = resolve_profile(profile, env_values)
    directory = Path(
        config_dir or env_values.get("LUIM_CONFIG_DIR") or DEFAULT_CONFIG_DIR
    )

    merged = _read_yaml(directory / "base.yaml")
    merged = deep_merge(merged, _read_yaml(directory / "profiles" / f"{resolved}.yaml"))
    merged = deep_merge(merged, env_layer(env_values))
    if overrides:
        merged = deep_merge(merged, overrides)
    merged["profile"] = resolved

    try:
        config = AppConfig.model_validate(merged)
    except ValidationError as exc:
        raise ConfigError(f"[{resolved}] {_format_validation_error(exc)}") from None

    enforce = (resolved == "prod") if strict is None else strict
    if enforce:
        problems = config.strict_problems()
        if problems:
            details = "\n".join(f"  - {p}" for p in problems)
            raise ConfigError(f"[{resolved}] strict checks failed:\n{details}")
    return config


@lru_cache(maxsize=1)
def get_config() -> AppConfig:
    """Process-wide config from the real environment (cached)."""
    return load_config()


def masked_dump(config: AppConfig) -> dict[str, Any]:
    """JSON-safe dict with SecretStr values and URL passwords masked."""
    data = config.model_dump(mode="json")  # SecretStr -> "**********"

    def _mask(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: _mask(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_mask(v) for v in node]
        if isinstance(node, str) and "://" in node:
            return mask_url(node)
        return node

    return _mask(data)


def render_masked(config: AppConfig) -> str:
    return yaml.safe_dump(masked_dump(config), sort_keys=False, default_flow_style=False)


# --------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m luim.config.loader", description="Validate or show LUIM configuration."
    )
    parser.add_argument("--validate", action="store_true", help="validate profiles (all unless --profile)")
    parser.add_argument("--profile", choices=PROFILES, help="only this profile")
    parser.add_argument(
        "--strict", action="store_true", help="treat production-readiness problems as failures"
    )
    parser.add_argument("--show", action="store_true", help="print merged config (secrets masked)")
    parser.add_argument("--config-dir", help="override the config directory")
    args = parser.parse_args(argv)

    if not args.validate and not args.show:
        parser.print_help()
        return 2

    env_values = _canonical_env(dict(env) if env is not None else read_environment())
    if args.profile:
        profiles = [args.profile]
    elif args.validate:
        profiles = list(PROFILES)
    else:
        profiles = [resolve_profile(None, env_values)]

    failures = warnings = 0
    for name in profiles:
        try:
            config = load_config(name, env=env_values, config_dir=args.config_dir, strict=False)
        except ConfigError as exc:
            failures += 1
            print(f"[FAIL] {name:<5} {exc}")
            continue

        # Strict (production-readiness) checks only apply to prod; dev/test use dev secrets on purpose.
        problems = config.strict_problems() if name == "prod" else []
        if args.validate:
            if not problems:
                detail = "strict checks pass" if name == "prod" else "no strict checks for this profile"
                print(f"[OK]   {name:<5} schema valid, {detail}")
            elif args.strict:
                failures += 1
                print(f"[FAIL] {name:<5} strict checks failed:")
            else:
                warnings += 1
                print(f"[OK]   {name:<5} schema valid; strict checks would fail (enforced at runtime):")
            for problem in problems:
                print(f"         - {problem}")
        if args.show:
            print(f"# ---- profile: {name} (secrets masked) ----")
            print(render_masked(config), end="")

    if args.validate:
        total = len(profiles)
        if failures:
            print(f"{failures} of {total} profile(s) failed validation.")
        else:
            suffix = f" {warnings} strict warning(s); use --strict to enforce." if warnings else ""
            print(f"All {total} profile(s) valid.{suffix}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
