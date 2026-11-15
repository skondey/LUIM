"""Production secret check (Req 16.4, 16.5).

In the production profile the Platform must refuse to start when any required
secret is:

* ``missing``      - not set at all
* ``empty``        - set to an empty / whitespace-only value
* ``placeholder``  - equal to a placeholder value from the example environment
  files (``.env*.example``), the development database password, or still
  starting with the ``change_me`` placeholder prefix (same rule as
  :meth:`ddi_ai.config.schema.AppConfig.strict_problems`)
* ``too_short``    - a Platform-generated secret (JWT key, ``SECRET_KEY``,
  database password, data KEK, index key, signing key) shorter than 32
  characters

Required secrets (Req 16.4): the generated secrets above, the Payment_Provider
keys (``STRIPE_SECRET_KEY``, ``STRIPE_WEBHOOK_SECRET``) while ``billing.provider``
is ``stripe``, and the API key of every LLM / voice provider the configuration
actually routes to.

:func:`check_production_secrets` is pure: it returns :class:`SecretProblem`
records naming the setting and the reason, never the value.
:func:`enforce_or_exit` runs it for the prod profile, prints the problems to
stderr and exits non-zero. Startup wiring lives in the API app (task 7.17).

Settings are read with ``getattr`` and safe defaults so secrets that a given
schema version does not define yet (e.g. ``DDI_DATA_KEK``) are reported as
missing instead of crashing the check.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TextIO
from urllib.parse import unquote, urlsplit

from ddi_ai.config.env_names import read
from ddi_ai.config.schema import (
    DEV_DEFAULT_DB_PASSWORD,
    MIN_SECRET_KEY_LENGTH,
    SECRET_KEY_PLACEHOLDER_PREFIX,
)

Reason = Literal["missing", "empty", "placeholder", "too_short"]

# Platform-generated secrets must be at least this long (Req 16.5).
MIN_GENERATED_SECRET_LENGTH = MIN_SECRET_KEY_LENGTH  # 32
EXIT_CODE = 1
# Extra directory searched for `.env*.example` (e.g. in a container image). Read as
# LUIM_ENV_EXAMPLE_DIR, or the deprecated DDI_ENV_EXAMPLE_DIR.
EXAMPLE_DIR_ENV = "LUIM_ENV_EXAMPLE_DIR"
REPO_ROOT = Path(__file__).resolve().parents[2]

# Test-only keys for the legacy fixtures (Req 34.19). The values are fake and never valid in production.
TEST_ONLY_KEYS_PATH = REPO_ROOT / "tests" / "fixtures" / "legacy" / "keys.json"


def load_test_only_keys(path: str | os.PathLike[str] = TEST_ONLY_KEYS_PATH) -> frozenset[str]:
    """Values under ``keys`` in the test-only keys file. Empty when the file is absent (for example in a container image)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    keys = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(keys, dict):
        return frozenset()
    return frozenset(value.strip() for value in keys.values() if isinstance(value, str) and value.strip())


TEST_ONLY_KEYS: frozenset[str] = load_test_only_keys()

# Placeholders always rejected, even when no example file is available.
BUILTIN_PLACEHOLDERS: frozenset[str] = frozenset({DEV_DEFAULT_DB_PASSWORD}) | TEST_ONLY_KEYS

_REASON_TEXT: dict[str, str] = {
    "missing": "is not set",
    "empty": "is empty",
    "placeholder": "equals a placeholder value from the example environment files",
    "too_short": f"is shorter than {MIN_GENERATED_SECRET_LENGTH} characters",
}

# provider name -> (env var, SecretsSection field)
LLM_PROVIDER_KEYS: dict[str, tuple[str, str]] = {
    "anthropic": ("ANTHROPIC_API_KEY", "anthropic_api_key"),
    "openai": ("OPENAI_API_KEY", "openai_api_key"),
    "azure": ("AZURE_API_KEY", "azure_api_key"),
}
# Self-hosted / offline voice providers (xtts, f5tts, piper, fake) need no key.
VOICE_PROVIDER_KEYS: dict[str, tuple[str, str]] = {
    "elevenlabs": ("ELEVENLABS_API_KEY", "elevenlabs_api_key"),
    "cartesia": ("CARTESIA_API_KEY", "cartesia_api_key"),
}

# (env var, SecretsSection field) for generated secrets other than the DB password.
_GENERATED_SECRETS: tuple[tuple[str, str], ...] = (
    ("JWT_SECRET", "jwt_secret"),
    ("SECRET_KEY", "secret_key"),
    ("DDI_DATA_KEK", "ddi_data_kek"),
    ("DDI_INDEX_KEY", "ddi_index_key"),
    ("DDI_SIGNING_KEY", "ddi_signing_key"),
)
_STRIPE_SECRETS: tuple[tuple[str, str], ...] = (
    ("STRIPE_SECRET_KEY", "stripe_secret_key"),
    ("STRIPE_WEBHOOK_SECRET", "stripe_webhook_secret"),
)
DATABASE_PASSWORD_SETTING = "DATABASE_URL (password)"


@dataclass(frozen=True)
class SecretProblem:
    """One failing secret. Holds the setting name and reason only, never the value."""

    setting: str
    reason: Reason

    @property
    def message(self) -> str:
        return f"{self.setting} {_REASON_TEXT[self.reason]}"

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class RequiredSecret:
    setting: str  # name shown to the operator (env var)
    generated: bool  # Platform-generated: minimum length applies
    read: Callable[[Any], str | None]  # config -> raw value, None when unset


# ------------------------------------------------------------ placeholders

_ASSIGNMENT = re.compile(r"^\s*#?\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")


def _url_password(value: str) -> str | None:
    try:
        password = urlsplit(value).password
    except ValueError:
        return None
    return unquote(password) if password is not None else None


def parse_example_env(text: str) -> set[str]:
    """Non-empty values assigned in an example env file, commented examples included.

    For URL values (``DATABASE_URL=postgresql://user:pw@...``) the embedded
    password is added too, so it is rejected as a database password.
    """
    values: set[str] = set()
    for line in text.splitlines():
        match = _ASSIGNMENT.match(line)
        if match is None:
            continue
        raw = match.group(2).strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
            value = raw[1:-1].strip()
        else:
            value = re.split(r"\s+#", raw, maxsplit=1)[0].strip()
        if not value:
            continue
        values.add(value)
        if "://" in value:
            password = _url_password(value)
            if password:
                values.add(password)
    return values


def default_example_dirs() -> list[Path]:
    """``$LUIM_ENV_EXAMPLE_DIR`` (or ``$DDI_ENV_EXAMPLE_DIR``) if set, the working directory and the repo root."""
    dirs: list[Path] = []
    extra = (read(os.environ, "ENV_EXAMPLE_DIR") or "").strip()
    if extra:
        dirs.append(Path(extra))
    dirs.extend([Path.cwd(), REPO_ROOT])
    return dirs


def load_placeholders(search_dirs: Iterable[str | os.PathLike[str]] | None = None) -> frozenset[str]:
    """Placeholder values parsed from every ``.env*.example`` in ``search_dirs``."""
    values: set[str] = set()
    seen: set[Path] = set()
    for directory in search_dirs if search_dirs is not None else default_example_dirs():
        path = Path(directory)
        if not path.is_dir():
            continue
        for file in sorted(path.glob(".env*.example")):
            resolved = file.resolve()
            if resolved in seen or not file.is_file():
                continue
            seen.add(resolved)
            try:
                values |= parse_example_env(file.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                continue  # unreadable example file: built-in placeholders still apply
    return frozenset(values)


# ---------------------------------------------------------- required set


def _raw(value: Any) -> str | None:
    if value is None:
        return None
    getter = getattr(value, "get_secret_value", None)
    if callable(getter):
        value = getter()
    return value if isinstance(value, str) else str(value)


def _secret_reader(field: str) -> Callable[[Any], str | None]:
    def read(config: Any) -> str | None:
        return _raw(getattr(getattr(config, "secrets", None), field, None))

    return read


def _database_password(config: Any) -> str | None:
    url = getattr(getattr(config, "database", None), "url", None)
    if not url:
        return None
    return _url_password(str(url))


def _uses_stripe(config: Any) -> bool:
    billing = getattr(config, "billing", None)
    provider = getattr(billing, "provider", "stripe") if billing is not None else "stripe"
    return str(provider).lower() == "stripe"


def _unique(items: Iterable[Any]) -> list[str]:
    out: list[str] = []
    for item in items:
        if item and str(item) not in out:
            out.append(str(item))
    return out


def _llm_providers(config: Any) -> list[str]:
    llm = getattr(config, "llm", None)
    providers: list[Any] = [getattr(llm, "default_provider", None)]
    router = getattr(llm, "router", None) or {}
    providers.extend(getattr(route, "provider", None) for route in router.values())
    rag = getattr(config, "rag", None)
    if getattr(rag, "enabled", False) and getattr(rag, "embedder", "litellm") == "litellm":
        providers.append(getattr(rag, "embedding_provider", None))
    return _unique(providers)


def _voice_providers(config: Any) -> list[str]:
    voice = getattr(config, "voice", None)
    providers: list[Any] = [getattr(voice, "engine", None) or getattr(voice, "default_provider", None)]
    stock = getattr(voice, "stock_voice", None)
    if getattr(stock, "enabled", False):
        providers.append(getattr(stock, "provider", None))
    return _unique(providers)


def required_secrets(config: Any) -> list[RequiredSecret]:
    """Secrets required in production for this configuration, in report order."""
    specs = [RequiredSecret(name, True, _secret_reader(field)) for name, field in _GENERATED_SECRETS]
    specs.insert(2, RequiredSecret(DATABASE_PASSWORD_SETTING, True, _database_password))
    if _uses_stripe(config):
        specs.extend(RequiredSecret(name, False, _secret_reader(field)) for name, field in _STRIPE_SECRETS)
    for mapping, providers in (
        (LLM_PROVIDER_KEYS, _llm_providers(config)),
        (VOICE_PROVIDER_KEYS, _voice_providers(config)),
    ):
        for provider in providers:
            entry = mapping.get(provider.lower())
            if entry is not None and all(s.setting != entry[0] for s in specs):
                specs.append(RequiredSecret(entry[0], False, _secret_reader(entry[1])))
    return specs


# ------------------------------------------------------------------ check


def classify_secret(raw: str | None, *, generated: bool, placeholders: frozenset[str]) -> Reason | None:
    """Reason a secret value fails, or ``None`` when it is valid."""
    if raw is None:
        return "missing"
    value = raw.strip()
    if not value:
        return "empty"
    if value in placeholders or value in TEST_ONLY_KEYS or value.lower().startswith(SECRET_KEY_PLACEHOLDER_PREFIX):
        return "placeholder"
    if generated and len(value) < MIN_GENERATED_SECRET_LENGTH:
        return "too_short"
    return None


def _resolve_config(settings: Any) -> Any:
    """Accept an ``AppConfig`` (or anything with ``.secrets``) or a ``Settings`` built from one."""
    if getattr(settings, "secrets", None) is not None:
        return settings
    config = getattr(settings, "config", None)
    if config is not None and getattr(config, "secrets", None) is not None:
        return config
    raise TypeError("check_production_secrets needs an AppConfig or a Settings built from one")


def check_production_secrets(
    settings: Any, *, placeholders: Iterable[str] | None = None
) -> list[SecretProblem]:
    """Return one :class:`SecretProblem` per failing required secret (empty list = pass).

    Args:
        settings: ``AppConfig`` or ``Settings`` (from ``get_settings()``).
        placeholders: placeholder values to reject. ``None`` parses the
            ``.env*.example`` files (:func:`load_placeholders`). Built-in
            placeholders are always added.
    """
    config = _resolve_config(settings)
    rejected = (frozenset(placeholders) if placeholders is not None else load_placeholders()) | BUILTIN_PLACEHOLDERS
    problems: list[SecretProblem] = []
    for spec in required_secrets(config):
        reason = classify_secret(spec.read(config), generated=spec.generated, placeholders=rejected)
        if reason is not None:
            problems.append(SecretProblem(spec.setting, reason))
    return problems


def format_problems(problems: Iterable[SecretProblem]) -> str:
    lines = [f"  - {p.message}" for p in problems]
    return "production secret check failed; refusing to start:\n" + "\n".join(lines)


def enforce_or_exit(
    settings: Any | None = None,
    *,
    stream: TextIO | None = None,
    placeholders: Iterable[str] | None = None,
) -> None:
    """In the prod profile, exit with status 1 when any required secret fails.

    Prints each failing setting and reason to ``stream`` (stderr by default),
    never a value. Other profiles return without checking.
    """
    out = stream if stream is not None else sys.stderr
    if settings is None:
        from ddi_ai.config.loader import ConfigError, get_config

        try:
            config = get_config()
        except ConfigError as exc:  # messages name fields, never values
            print(f"configuration could not be loaded; refusing to start:\n{exc}", file=out)
            raise SystemExit(EXIT_CODE) from None
    else:
        config = _resolve_config(settings)

    if getattr(config, "profile", None) != "prod":
        return
    problems = check_production_secrets(config, placeholders=placeholders)
    if problems:
        print(format_problems(problems), file=out, flush=True)
        raise SystemExit(EXIT_CODE)


__all__ = [
    "BUILTIN_PLACEHOLDERS",
    "MIN_GENERATED_SECRET_LENGTH",
    "SecretProblem",
    "TEST_ONLY_KEYS",
    "check_production_secrets",
    "classify_secret",
    "enforce_or_exit",
    "format_problems",
    "load_placeholders",
    "load_test_only_keys",
    "parse_example_env",
    "required_secrets",
]
