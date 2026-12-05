"""Verify the server-side Supabase PostgreSQL deployment contract.

This command deliberately reads only server-side environment/configuration and
never prints a database URL, password, token, or database exception message.
Use configuration mode in CI::

    python scripts/verify_supabase.py --dry-run --env-file .env.production

Use live mode from an operator-controlled deployment environment::

    python scripts/verify_supabase.py --live

The live check is read-only. It does not run migrations or change extensions.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit

try:
    from dotenv import dotenv_values
except ImportError:  # pragma: no cover - the project runtime pins python-dotenv
    dotenv_values = None  # type: ignore[assignment]


DEFAULT_POOL_SIZE = 5
DEFAULT_MAX_OVERFLOW = 10
DEFAULT_WORKER_PROCESSES = 1
DEFAULT_MIN_POSTGRES_MAJOR = 14
DEFAULT_CONNECT_TIMEOUT_SECONDS = 5

# The application uses a QueuePool. Transaction-mode Supavisor (port 6543)
# cannot safely provide that session-oriented pool contract.
POOLER_SESSION_PORT = 5432
POOLER_TRANSACTION_PORT = 6543


@dataclass(frozen=True)
class DatabaseTarget:
    """A redacted, validated view of the configured database target."""

    url: str
    host: str
    port: int
    mode: str
    sslmode: str


@dataclass(frozen=True)
class PoolRequirements:
    pool_size: int
    max_overflow: int
    worker_processes: int

    @property
    def connections_per_process(self) -> int:
        return self.pool_size + self.max_overflow

    @property
    def total_connections(self) -> int:
        return self.connections_per_process * self.worker_processes


@dataclass(frozen=True)
class DatabaseFacts:
    postgres_major: int
    max_connections: int
    reserved_connections: int
    vector_available: bool
    vector_version: str | None


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    message: str
    action: str | None = None


class ConfigurationError(ValueError):
    """Raised for a safe, operator-actionable configuration problem."""


def _env_value(env: Mapping[str, str], name: str) -> str | None:
    """Read an environment value case-insensitively without exposing it."""
    wanted = name.upper()
    for key, value in env.items():
        if key.upper() == wanted and str(value).strip():
            return str(value).strip()
    return None


def read_environment(env_file: str | os.PathLike[str] | None = ".env") -> dict[str, str]:
    """Layer an optional dotenv file below the real process environment."""
    values: dict[str, str] = {}
    if env_file and dotenv_values is not None:
        path = Path(env_file)
        if path.is_file():
            values.update({key: value for key, value in dotenv_values(path).items() if value is not None})
    values.update({key: value for key, value in os.environ.items()})
    return values


def _parse_positive_int(raw: str | None, name: str, *, allow_zero: bool = False) -> int:
    if raw is None:
        raise ConfigurationError(f"{name} must be set")
    try:
        value = int(raw)
    except ValueError:
        raise ConfigurationError(f"{name} must be an integer") from None
    minimum = 0 if allow_zero else 1
    if value < minimum:
        qualifier = "non-negative" if allow_zero else "positive"
        raise ConfigurationError(f"{name} must be {qualifier}")
    return value



def _is_placeholder(value: str) -> bool:
    lowered = unquote(value).strip().lower()
    return lowered in {
        "",
        "password",
        "postgres",
        "change_me",
        "change-me",
        "changeme",
        "your-password",
        "your_password",
        "example",
        "example-password",
        "ddi_ai_dev_password",
    } or "change_me" in lowered or "replace" in lowered


def _supabase_host_kind(host: str) -> str | None:
    normalized = host.rstrip(".").lower()
    if normalized.startswith("db.") and normalized.endswith(".supabase.co"):
        return "direct"
    if normalized.endswith(".pooler.supabase.com"):
        return "pooler"
    return None


def _normalise_mode(raw: str | None) -> str:
    mode = (raw or "auto").strip().lower().replace("-", "_")
    aliases = {
        "auto": "auto",
        "direct": "direct",
        "session": "session",
        "pooler_session": "session",
        "transaction": "transaction",
        "pooler_transaction": "transaction",
    }
    if mode not in aliases:
        raise ConfigurationError("SUPABASE_CONNECTION_MODE must be direct, session, transaction, or auto")
    return aliases[mode]


def validate_database_url(url: str | None, mode: str | None = None) -> DatabaseTarget:
    """Validate and classify a Supabase PostgreSQL URL without printing it."""
    if not url:
        raise ConfigurationError("DATABASE_URL is missing; provide the server-side Supabase URL")

    try:
        parts = urlsplit(url)
    except ValueError:
        raise ConfigurationError("DATABASE_URL is malformed; check the PostgreSQL URL syntax") from None

    scheme = parts.scheme.lower()
    if scheme not in {"postgresql", "postgresql+psycopg", "postgresql+psycopg_async", "postgres"}:
        raise ConfigurationError("DATABASE_URL must use PostgreSQL with psycopg or a plain postgresql scheme")
    if not parts.hostname or not parts.username or parts.password is None:
        raise ConfigurationError("DATABASE_URL must include a server-side username and password")
    if not parts.path or parts.path == "/":
        raise ConfigurationError("DATABASE_URL must include the Supabase database name")
    if _is_placeholder(parts.password):
        raise ConfigurationError("DATABASE_URL contains a placeholder or development password")
    if parts.hostname.lower() in {"localhost", "127.0.0.1", "::1"}:
        raise ConfigurationError("DATABASE_URL points to a local database; provide the Supabase deployment URL")

    host = parts.hostname.rstrip(".").lower()
    host_kind = _supabase_host_kind(host)
    if host_kind is None:
        raise ConfigurationError("DATABASE_URL host is not a supported Supabase direct or pooler host")

    try:
        port = parts.port or 5432
    except ValueError:
        raise ConfigurationError("DATABASE_URL has an invalid PostgreSQL port") from None

    query = parse_qs(parts.query, keep_blank_values=True)
    sslmodes = query.get("sslmode", [])
    sslmode = (sslmodes[-1] if sslmodes else "").lower()
    if sslmode not in {"require", "verify-ca", "verify-full"}:
        raise ConfigurationError("DATABASE_URL must set sslmode=require, verify-ca, or verify-full")

    requested_mode = _normalise_mode(mode)
    if requested_mode == "auto":
        if host_kind == "direct":
            requested_mode = "direct"
        elif port == POOLER_SESSION_PORT:
            requested_mode = "session"
        elif port == POOLER_TRANSACTION_PORT:
            requested_mode = "transaction"
        else:
            raise ConfigurationError("cannot infer Supabase pooler mode from the URL port; set SUPABASE_CONNECTION_MODE")

    if requested_mode == "direct" and (host_kind != "direct" or port != 5432):
        raise ConfigurationError("direct mode requires a db.<project>.supabase.co host on port 5432")
    if requested_mode == "session" and (host_kind != "pooler" or port != POOLER_SESSION_PORT):
        raise ConfigurationError("session pooler mode requires a Supabase pooler host on port 5432")
    if requested_mode == "transaction":
        raise ConfigurationError(
            "transaction pooler mode on port 6543 is incompatible with this app's SQLAlchemy session pool; use direct or session mode"
        )

    return DatabaseTarget(url=url, host=host, port=port, mode=requested_mode, sslmode=sslmode)


def read_pool_requirements(env: Mapping[str, str]) -> PoolRequirements:
    """Read the SQLAlchemy pool contract, using the application's defaults."""
    return PoolRequirements(
        pool_size=_parse_positive_int(_env_value(env, "SQLALCHEMY_POOL_SIZE") or str(DEFAULT_POOL_SIZE), "SQLALCHEMY_POOL_SIZE"),
        max_overflow=_parse_positive_int(
            _env_value(env, "SQLALCHEMY_MAX_OVERFLOW") or str(DEFAULT_MAX_OVERFLOW),
            "SQLALCHEMY_MAX_OVERFLOW",
            allow_zero=True,
        ),
        worker_processes=_parse_positive_int(
            _env_value(env, "SQLALCHEMY_WORKER_PROCESSES") or str(DEFAULT_WORKER_PROCESSES),
            "SQLALCHEMY_WORKER_PROCESSES",
        ),
    )


def _postgresql_url_for_psycopg(url: str) -> str:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if "+" in scheme:
        scheme = scheme.split("+", 1)[0]
    return urlunsplit((scheme, parts.netloc, parts.path, parts.query, parts.fragment))


def _safe_connection_error() -> str:
    return "database connection failed without exposing provider details"


def query_database(url: str, timeout_seconds: int = DEFAULT_CONNECT_TIMEOUT_SECONDS) -> DatabaseFacts:
    """Run read-only compatibility probes against the selected database."""
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError("psycopg is not installed in this runtime") from exc

    query = """
        SELECT
            current_setting('server_version_num'),
            current_setting('max_connections'),
            current_setting('superuser_reserved_connections'),
            COALESCE(current_setting('reserved_connections', true), '0'),
            EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector'),
            (SELECT extversion FROM pg_extension WHERE extname = 'vector')
    """
    try:
        with psycopg.connect(
            _postgresql_url_for_psycopg(url),
            connect_timeout=timeout_seconds,
            application_name="ddi-supabase-verify",
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query)
                row = cursor.fetchone()
    except Exception as exc:
        raise RuntimeError(_safe_connection_error()) from exc

    if not row or len(row) != 6:
        raise RuntimeError("database compatibility probe returned no usable result")
    try:
        version_num = int(row[0])
        max_connections = int(row[1])
        superuser_reserved = int(row[2])
        reserved = int(row[3] or 0)
    except (TypeError, ValueError):
        raise RuntimeError("database returned invalid connection-limit metadata") from None

    return DatabaseFacts(
        postgres_major=version_num // 10000,
        max_connections=max_connections,
        reserved_connections=superuser_reserved + reserved,
        vector_available=bool(row[4]),
        vector_version=str(row[5]) if row[5] else None,
    )


def configuration_checks(env: Mapping[str, str]) -> tuple[DatabaseTarget, PoolRequirements, list[CheckResult]]:
    """Validate all checks that do not require contacting Supabase."""
    checks: list[CheckResult] = []
    try:
        target = validate_database_url(_env_value(env, "DATABASE_URL"), _env_value(env, "SUPABASE_CONNECTION_MODE"))
        checks.append(CheckResult("database URL", True, f"Supabase {target.mode} mode configured for {target.host}:{target.port}"))
    except ConfigurationError as exc:
        target = None
        checks.append(CheckResult("database URL", False, str(exc), "Set DATABASE_URL to the server-side Supabase URL and review its sslmode and mode."))

    try:
        pool = read_pool_requirements(env)
        checks.append(
            CheckResult(
                "SQLAlchemy connection budget",
                True,
                f"requires {pool.total_connections} connections ({pool.connections_per_process} per process across {pool.worker_processes} process(es))",
            )
        )
    except ConfigurationError as exc:
        pool = None
        checks.append(CheckResult("SQLAlchemy connection budget", False, str(exc), "Set positive SQLAlchemy pool values or remove the invalid override."))

    if target is None or pool is None:
        raise ConfigurationError("configuration checks failed")
    return target, pool, checks


def _check_live_facts(facts: DatabaseFacts, pool: PoolRequirements, min_major: int) -> list[CheckResult]:
    effective = facts.max_connections - facts.reserved_connections
    return [
        CheckResult(
            "PostgreSQL compatibility",
            facts.postgres_major >= min_major,
            f"PostgreSQL {facts.postgres_major} detected (minimum supported major is {min_major})",
            None if facts.postgres_major >= min_major else "Upgrade the Supabase project or use a supported PostgreSQL version before migration.",
        ),
        CheckResult(
            "pgvector availability",
            facts.vector_available,
            f"pgvector is installed{f' ({facts.vector_version})' if facts.vector_version else ''}" if facts.vector_available else "pgvector extension is not installed",
            None if facts.vector_available else "Enable the vector extension in Supabase, then rerun this check before migrations.",
        ),
        CheckResult(
            "SQLAlchemy connection limit",
            effective >= pool.total_connections,
            f"{effective} non-reserved connection(s) available; SQLAlchemy needs {pool.total_connections}",
            None if effective >= pool.total_connections else "Reduce pool/process counts or raise the provider connection limit before starting the service.",
        ),
    ]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--dry-run",
        "--configuration",
        dest="dry_run",
        action="store_true",
        help="validate configuration without contacting Supabase",
    )
    mode.add_argument("--live", action="store_true", help="run read-only PostgreSQL probes against Supabase")
    parser.add_argument("--env-file", default=".env", help="optional dotenv file below process environment (default: .env)")
    parser.add_argument("--min-postgres-major", type=int, default=DEFAULT_MIN_POSTGRES_MAJOR, help="minimum PostgreSQL major version (default: 14)")
    parser.add_argument("--connect-timeout", type=int, default=DEFAULT_CONNECT_TIMEOUT_SECONDS, help="live connection timeout in seconds (default: 5)")
    return parser


def main(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.min_postgres_major < 1 or args.connect_timeout < 1:
        print("[FAIL] command limits must be positive", file=sys.stderr)
        return 2

    values = dict(env) if env is not None else read_environment(args.env_file)
    try:
        target, pool, checks = configuration_checks(values)
    except ConfigurationError:
        # The individual safe failures are emitted below; this exception only
        # stops live mode from attempting a connection with invalid settings.
        _, _, checks = _configuration_checks_without_raise(values)
        target = None
        pool = None

    failed = False
    for check in checks:
        status = "OK" if check.ok else "FAIL"
        print(f"[{status}] {check.name}: {check.message}")
        if not check.ok:
            failed = True
            if check.action:
                print(f"       Action: {check.action}")

    if failed:
        print("[FAIL] Supabase verification stopped; fix the reported server-side configuration and rerun.")
        return 1

    if args.dry_run:
        print("[OK] dry-run complete; live PostgreSQL, pgvector, and connection-limit checks were not contacted.")
        return 0

    assert target is not None and pool is not None
    try:
        facts = query_database(target.url, args.connect_timeout)
    except RuntimeError as exc:
        # RuntimeError messages in this module are intentionally pre-redacted.
        print(f"[FAIL] PostgreSQL compatibility probe: {exc}")
        print("       Action: confirm the deployment can reach Supabase, the server-side credentials are current, and SSL is required.")
        return 1

    live_checks = _check_live_facts(facts, pool, args.min_postgres_major)
    for check in live_checks:
        status = "OK" if check.ok else "FAIL"
        print(f"[{status}] {check.name}: {check.message}")
        if not check.ok and check.action:
            print(f"       Action: {check.action}")
        failed = failed or not check.ok

    if failed:
        print("[FAIL] Supabase verification found deployment blockers; no migrations were run.")
        return 1
    print("[OK] Supabase verification passed; the database is ready for the separate backup and migration guards.")
    return 0


def _configuration_checks_without_raise(env: Mapping[str, str]) -> tuple[None, None, list[CheckResult]]:
    """Collect independent configuration failures so CLI output remains useful."""
    checks: list[CheckResult] = []
    try:
        target = validate_database_url(_env_value(env, "DATABASE_URL"), _env_value(env, "SUPABASE_CONNECTION_MODE"))
        checks.append(CheckResult("database URL", True, f"Supabase {target.mode} mode configured for {target.host}:{target.port}"))
    except ConfigurationError as exc:
        checks.append(CheckResult("database URL", False, str(exc), "Set DATABASE_URL to the server-side Supabase URL and review its sslmode and mode."))
    try:
        pool = read_pool_requirements(env)
        checks.append(CheckResult("SQLAlchemy connection budget", True, f"requires {pool.total_connections} connections ({pool.connections_per_process} per process across {pool.worker_processes} process(es))"))
    except ConfigurationError as exc:
        checks.append(CheckResult("SQLAlchemy connection budget", False, str(exc), "Set positive SQLAlchemy pool values or remove the invalid override."))
    return None, None, checks


if __name__ == "__main__":
    raise SystemExit(main())
