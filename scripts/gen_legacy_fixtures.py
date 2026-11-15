#!/usr/bin/env python3
"""Generate the pre-rename compatibility fixtures (LUIM rebrand, Req 34.19; design I.7).

The operator runs this once on the pre-rename tree, before scripts/rename_package.py moves the package::

    .\\.venv\\Scripts\\python.exe scripts\\gen_legacy_fixtures.py

It imports the pre-rename package and writes tests/fixtures/legacy/: a refresh cookie with its session row, a
CSRF token, an access JWT, an encrypted record, a queued Celery message, the registered Celery task names, a run
checkpoint, an LLM cache entry, an env file that uses only DDI_ names with its resolved configuration, the Alembic
revision chain, and manifest.json with the SHA-256 of every other file.

Inputs are the test-only keys in tests/fixtures/legacy/keys.json and a fixed clock. Tokens, wrapped keys and nonces
are random, so the output differs between runs. The manifest and the compatibility tests use the stored hashes.

The script refuses to run (exit 2, nothing written) when the luim/ directory exists. It also writes nothing when a
generated file holds a legacy name that scripts/package_rename_allowlist.json does not cover with an entry of kind
legacy_fixture (exit 1, the findings are printed).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from package_rename_common import OLD_PACKAGE, RenameCheckError, load_allowlist, scan_content  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LUIM_DIR = ROOT / "luim"
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "legacy"
KEYS_PATH = FIXTURE_DIR / "keys.json"
ALLOWLIST_PATH = ROOT / "scripts" / "package_rename_allowlist.json"
MIGRATIONS_DIR = ROOT / "migrations" / "versions"
FIXTURE_PREFIX = "tests/fixtures/legacy/"

GENERATOR_PATH = "scripts/gen_legacy_fixtures.py"
GENERATOR_VERSION = 1
FIXED_CLOCK = datetime(2027, 3, 1, 9, 0, 0, tzinfo=UTC)

# Identifiers are fixed so that the fixtures are easy to read. Random values are tokens, keys and nonces only.
USER_ID = "5f0e7c1a-3b2d-4e8f-9a61-0000000000a1"
RUN_ID = "5f0e7c1a-3b2d-4e8f-9a61-0000000000b2"
TASK_ID = "5f0e7c1a-3b2d-4e8f-9a61-0000000000c3"
RECORD_ID = "5f0e7c1a-3b2d-4e8f-9a61-0000000000d4"
LESSON_ID = "lesson-legacy-001"
RECORD_TABLE = "users"
RECORD_COLUMN = "email"
RECORD_CATEGORY = "email"
RECORD_PLAINTEXT = "legacy.user@example.test"
CACHE_MODEL = "legacy-fixture-model"
CACHE_ROLE = "researcher"
CACHE_MESSAGES = [{"role": "user", "content": "Map the topic: legacy fixture"}]

REQUIRED_KEYS = ("data_kek", "index_key", "signing_key", "jwt_secret", "secret_key")
TEST_KEY_PREFIX = "test-only-"
MIN_KEY_LENGTH = 32
# Config attributes whose resolved values are written as SHA-256 digests in env_resolved.json.
SECRET_FIELDS = ("ddi_data_kek", "ddi_index_key", "ddi_signing_key", "jwt_secret", "secret_key")

REVISION_RE = re.compile(r"^revision\b[^=\n]*=\s*['\"]([^'\"]+)['\"]", re.MULTILINE)
DOWN_REVISION_RE = re.compile(r"^down_revision\b[^=\n]*=\s*(None|['\"]([^'\"]*)['\"])", re.MULTILINE)


class GenerationError(Exception):
    """The fixtures cannot be generated. The message names the cause and never a key value."""


def _legacy(module: str) -> Any:
    """Import a module of the pre-rename package. The package name is built at run time, not written in this file."""
    return importlib.import_module(f"{OLD_PACKAGE}.{module}")


def _clock() -> datetime:
    return FIXED_CLOCK


def _iso(value: datetime) -> str:
    return value.isoformat()


def _json_bytes(doc: Any) -> bytes:
    return (json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n").encode("utf-8")


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _secret_text(value: Any) -> str:
    if value is None:
        raise GenerationError("a secret that the fixtures need is not set in the resolved configuration")
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if callable(getter) else value)


def _jsonable(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return _iso(value)
    return value


def load_keys() -> dict[str, str]:
    """Read the test-only keys. Each key must start with the test-only prefix and be long enough for the code."""
    try:
        doc = json.loads(KEYS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GenerationError(f"cannot read {KEYS_PATH.relative_to(ROOT).as_posix()} ({type(exc).__name__})") from exc
    keys = doc.get("keys") if isinstance(doc, dict) else None
    if not isinstance(keys, dict):
        raise GenerationError("keys.json must hold a 'keys' object")
    result: dict[str, str] = {}
    for name in REQUIRED_KEYS:
        value = keys.get(name)
        if not isinstance(value, str) or not value.startswith(TEST_KEY_PREFIX) or len(value) < MIN_KEY_LENGTH:
            raise GenerationError(
                f"keys.json key {name!r} must be a string starting with {TEST_KEY_PREFIX!r} "
                f"and at least {MIN_KEY_LENGTH} characters"
            )
        result[name] = value
    return result


def env_entries(keys: dict[str, str]) -> list[tuple[str, str]]:
    """The env file. Only DDI_ names, so the file exercises the deprecated-name fallback (Req 34.5 to 34.7)."""
    return [
        ("DDI_PROFILE", "dev"),
        ("DDI_DATA_KEK", keys["data_kek"]),
        ("DDI_INDEX_KEY", keys["index_key"]),
        ("DDI_SIGNING_KEY", keys["signing_key"]),
        ("DDI__SECRETS__JWT_SECRET", keys["jwt_secret"]),
        ("DDI__SECRETS__SECRET_KEY", keys["secret_key"]),
        ("DDI__APP__LOG_LEVEL", "WARNING"),
    ]


async def _session_pair(manager: Any, user_id: str) -> Any:
    return await manager.create(user_id, user_agent="legacy-fixture", ip=None)


def build_files(keys: dict[str, str]) -> dict[str, bytes]:
    """Produce every fixture file in memory. Nothing is written here."""
    compat = _legacy("compat.legacy_names")
    loader = _legacy("config.loader")
    crypto = _legacy("security.crypto")
    csrf = _legacy("security.csrf")
    wiring = _legacy("api.wiring")
    jwt_keys = _legacy("accounts.jwt_keys")
    sessions = _legacy("accounts.sessions")
    celery_app = _legacy("workers.celery_app")
    state = _legacy("orchestrator.state_manager")
    run_model = _legacy("models.run")
    llm_cache = _legacy("cache.llm_cache")
    llm_client = _legacy("llm.client")
    research = _legacy("agents.research_models")
    files_mod = _legacy("storage.files")
    from kombu.serialization import dumps as kombu_dumps

    files: dict[str, bytes] = {}

    env_text = "".join(f"{name}={value}\n" for name, value in env_entries(keys))
    files["env.ddi"] = env_text.encode("utf-8")
    config = loader.load_config(env=dict(env_entries(keys)), env_file=None, strict=False)

    # Session: refresh cookie, its session row, and the CSRF token and access JWT bound to it.
    issuer = jwt_keys.JwtKeyring.from_secret(keys["jwt_secret"], clock=_clock)
    store = sessions.InMemorySessionStore()
    manager = sessions.SessionManager(store, issuer, clock=_clock)
    pair = asyncio.run(_session_pair(manager, USER_ID))
    session_doc = {
        "cookie": csrf.SESSION_COOKIE,
        "user_id": USER_ID,
        "epoch": 0,
        "refresh_token": pair.refresh_token,
        "refresh_token_hash": sessions.hash_token(pair.refresh_token),
        "refresh_expires_at": _iso(pair.refresh_expires_at),
        "session": {k: _jsonable(v) for k, v in asdict(pair.session).items()},
    }
    files["session.json"] = _json_bytes(session_doc)

    csrf_key = wiring.csrf_key_from_config(config)
    csrf_doc = {
        "cookie": csrf.CSRF_COOKIE,
        "header": csrf.CSRF_HEADER,
        "session_id": pair.session_id,
        "token": csrf.csrf_token_for(pair.session_id, csrf_key),
    }
    files["csrf.json"] = _json_bytes(csrf_doc)

    access = issuer.issue_access(USER_ID, pair.session_id, 0)
    claims = issuer.decode(access, jwt_keys.ACCESS_TOKEN_TYPE)
    jwt_doc = {
        "token": access,
        "algorithm": jwt_keys.JWT_ALGORITHM,
        "kid": jwt_keys.ENV_KID,
        "issuer": jwt_keys.JWT_ISSUER,
        "token_type": jwt_keys.ACCESS_TOKEN_TYPE,
        "user_id": USER_ID,
        "session_id": pair.session_id,
        "epoch": 0,
        "issued_at": _iso(FIXED_CLOCK),
        "expires_at": datetime.fromtimestamp(int(claims["exp"]), UTC).isoformat(),
    }
    files["jwt.json"] = _json_bytes(jwt_doc)

    # Encrypted record: a data key wrapped by the KEK, and one field encrypted with AAD bound to its row.
    envelope = crypto.Envelope(keys["data_kek"])
    wrapped = envelope.create_data_key(RECORD_CATEGORY)
    row_aad = crypto.aad(RECORD_TABLE, RECORD_COLUMN, RECORD_ID)
    ciphertext = envelope.encrypt(RECORD_CATEGORY, RECORD_PLAINTEXT, row_aad)
    record_doc = {
        "category": RECORD_CATEGORY,
        "table": RECORD_TABLE,
        "column": RECORD_COLUMN,
        "row_id": RECORD_ID,
        "aad": row_aad.decode("utf-8"),
        "wrapped_dek": _b64(wrapped),
        "ciphertext": _b64(ciphertext),
        "expected_plaintext": RECORD_PLAINTEXT,
    }
    files["encrypted_record.json"] = _json_bytes(record_doc)

    # Celery: the raw message for the script task, and every task name registered by the pre-rename app.
    app = celery_app.make_celery_app(eager=True)
    task_names = sorted(name for name in app.tasks if not name.startswith("celery."))
    script_task = compat.GENERATE_LESSON_SCRIPT_TASK
    if script_task not in task_names:
        raise GenerationError("the script task is not registered in the pre-rename Celery app")
    payload = {"lesson_id": LESSON_ID, "attempt": 1}
    message = app.amqp.as_task_v2(TASK_ID, script_task, args=(payload,), kwargs={})
    content_type, content_encoding, body = kombu_dumps(message.body, serializer="json")
    body_bytes = body if isinstance(body, bytes) else str(body).encode("utf-8")
    celery_doc = {
        "task_id": TASK_ID,
        "headers": message.headers,
        "properties": message.properties,
        "content-type": content_type,
        "content-encoding": content_encoding,
        "body": _b64(body_bytes),
    }
    files["celery_message.json"] = _json_bytes(celery_doc)
    files["celery_task_names.json"] = _json_bytes(task_names)

    # Run checkpoint: the run as the state manager saves it, under the run key prefix.
    run = run_model.GenerationRun(
        id=UUID(RUN_ID),
        program_name="Legacy fixture program",
        status="running",
        phase="execute",
        started_at=FIXED_CLOCK,
        created_at=FIXED_CLOCK,
        updated_at=FIXED_CLOCK,
    )
    completed = ["task-understand", "task-scope-check"]
    state.InMemoryStateManager().save(
        run, {"cursor": 2, "outline": ["Introduction"]}, completed=completed, now=FIXED_CLOCK
    )
    run_value = run.to_json(indent=None)
    checkpoint_doc = {
        "key": state.DEFAULT_KEY_PREFIX + RUN_ID,
        "run_id": RUN_ID,
        "phase": run.phase,
        "completed_task_ids": completed,
        "value_base64": _b64(run_value.encode("utf-8")),
    }
    files["run_checkpoint.json"] = _json_bytes(checkpoint_doc)

    # LLM cache: the key for one structured request, and the cache entry as the file cache stores it.
    schema = research.TopicMapDraft
    schema_path = compat.to_legacy_path(f"{schema.__module__}.{schema.__qualname__}")
    cache_key = llm_cache.llm_cache_key(
        kind="complete_json",
        model=CACHE_MODEL,
        messages=CACHE_MESSAGES,
        schema_name=schema_path,
        params={},
        role=CACHE_ROLE,
    )
    instance = schema(resolved_name="Legacy fixture topic").model_dump(mode="json")
    response = llm_client.LLMResponse(
        text="{}",
        model=CACHE_MODEL,
        provider="legacy-fixture",
        prompt_tokens=10,
        completion_tokens=20,
        cost_usd=Decimal("0.0001"),
        latency_s=0.0,
        role=CACHE_ROLE,
        finish_reason="stop",
    )
    cached_value = {"instance": instance, "response": llm_cache._response_to_dict(response)}
    with tempfile.TemporaryDirectory() as tmp:
        storage = files_mod.LocalFileStorage(tmp)
        cache = llm_cache.JsonFileCache(storage, "cache/llm/", llm_cache.DEFAULT_TTL_SECONDS, clock=_clock)
        cache.set(cache_key, cached_value)
        cache_path = cache.path(cache_key)
        try:
            stored = storage.read_bytes(cache_path)
        except OSError as exc:
            raise GenerationError("the LLM cache did not store the entry") from exc
        envelope_doc = json.loads(stored.decode("utf-8"))
    llm_doc = {
        "kind": "complete_json",
        "model": CACHE_MODEL,
        "role": CACHE_ROLE,
        "params": {},
        "messages": CACHE_MESSAGES,
        "schema": schema_path,
        "key": cache_key,
        "cache_path": cache_path,
        "envelope": envelope_doc,
    }
    files["llm_cache.json"] = _json_bytes(llm_doc)

    # Resolved configuration for the keys the env file sets. Secrets are written as SHA-256 digests.
    fields: dict[str, Any] = {"profile": config.profile, "app.log_level": config.app.log_level}
    for name in SECRET_FIELDS:
        fields[f"secrets.{name}"] = _digest(_secret_text(getattr(config.secrets, name)))
    env_resolved_doc = {
        "description": "Values set by env.ddi, resolved by the pre-rename loader. Secrets are SHA-256 digests.",
        "fields": fields,
    }
    files["env_resolved.json"] = _json_bytes(env_resolved_doc)

    # Alembic revision chain, read from the migration files without importing them.
    revisions = []
    for path in sorted(MIGRATIONS_DIR.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        rev = REVISION_RE.search(text)
        down = DOWN_REVISION_RE.search(text)
        if rev is None or down is None:
            raise GenerationError(f"{path.name}: revision or down_revision is not a plain string")
        revisions.append(
            {
                "file": path.name,
                "revision": rev.group(1),
                "down_revision": None if down.group(1) == "None" else down.group(2),
            }
        )
    files["alembic_revisions.json"] = _json_bytes(revisions)

    return files


def _commit() -> str:
    try:
        proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=False)
    except OSError:
        return "unknown"
    value = proc.stdout.strip()
    return value if proc.returncode == 0 and value else "unknown"


def add_manifest(files: dict[str, bytes]) -> dict[str, bytes]:
    """Add manifest.json last. Its files map holds the SHA-256 of every other file."""
    manifest = {
        "generator": GENERATOR_PATH,
        "generator_version": GENERATOR_VERSION,
        "commit": _commit(),
        "created_at": _iso(FIXED_CLOCK),
        "clock": _iso(FIXED_CLOCK),
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }
    files["manifest.json"] = _json_bytes(manifest)
    return files


def self_check(files: dict[str, bytes]) -> list[str]:
    """Scan each generated file with the Package_Rename_Check rules. Returns the findings the allowlist does not cover."""
    allowlist = load_allowlist(ALLOWLIST_PATH)
    findings: list[str] = []
    for name, data in files.items():
        text = data.decode("utf-8")
        findings.extend(finding.render() for finding in scan_content(FIXTURE_PREFIX + name, text, allowlist))
    return findings


def write_files(files: dict[str, bytes]) -> None:
    """Write each file through a temporary file in the same folder. manifest.json is written last."""
    if LUIM_DIR.exists():
        raise GenerationError(f"{LUIM_DIR.name}/ appeared while generating; nothing was written")
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        target = FIXTURE_DIR / name
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_bytes(data)
        os.replace(temporary, target)


def main() -> int:
    if LUIM_DIR.exists():
        print(
            f"refusing to run: {LUIM_DIR.name}/ exists. Run this script on the pre-rename tree, "
            "before scripts/rename_package.py moves the package. Nothing was written.",
            file=sys.stderr,
        )
        return 2
    try:
        keys = load_keys()
        files = add_manifest(build_files(keys))
        findings = self_check(files)
    except (GenerationError, RenameCheckError) as exc:
        print(f"cannot generate the legacy fixtures: {exc}. Nothing was written.", file=sys.stderr)
        return 1
    if findings:
        print("the generated fixtures contain legacy names that the allowlist does not cover:", file=sys.stderr)
        for line in findings:
            print(f"  {line}", file=sys.stderr)
        print(
            "add a legacy_fixture entry for each text to scripts/package_rename_allowlist.json and run again. "
            "Nothing was written.",
            file=sys.stderr,
        )
        return 1
    try:
        write_files(files)
    except (GenerationError, OSError) as exc:
        print(f"cannot write the legacy fixtures: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {len(files)} files to {FIXTURE_DIR.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
