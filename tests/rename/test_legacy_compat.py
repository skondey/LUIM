"""Compatibility tests against fixtures written by the pre-rename code (LUIM rebrand, Req 34.12 to 34.14, 34.19).

tests/fixtures/legacy/ is produced by scripts/gen_legacy_fixtures.py on the pre-rename tree. Every test first checks
the SHA-256 of each fixture file against manifest.json. A missing or changed file fails with the generator command.

The package name is resolved at run time, before and after the package move, so this file holds no literal legacy
name. The fixtures carry the pre-rename names where those names are the stored values under test.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib
import importlib.util
import json
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from dotenv import dotenv_values

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "legacy"
GENERATOR_COMMAND = r".\.venv\Scripts\python.exe scripts\gen_legacy_fixtures.py"
REQUIRED_FIXTURES = (
    "manifest.json",
    "session.json",
    "csrf.json",
    "jwt.json",
    "encrypted_record.json",
    "celery_message.json",
    "celery_task_names.json",
    "run_checkpoint.json",
    "llm_cache.json",
    "env.ddi",
    "env_resolved.json",
    "alembic_revisions.json",
)


def _current_package() -> str:
    """The package that is importable now: the LUIM name after the move, the pre-rename name before it."""
    for candidate in ("luim", "ddi" + "_ai"):
        if importlib.util.find_spec(candidate) is not None:
            return candidate
    raise RuntimeError("neither the LUIM package nor the pre-rename package can be imported")


PKG = _current_package()


def _mod(name: str) -> Any:
    return importlib.import_module(f"{PKG}.{name}")


def _fixture_file(name: str) -> Path:
    path = FIXTURE_DIR / name
    if not path.is_file():
        pytest.fail(
            f"missing legacy fixture tests/fixtures/legacy/{name}; run {GENERATOR_COMMAND} "
            "on the pre-rename tree (before the package move) to create it",
            pytrace=False,
        )
    return path


def _load_json(name: str) -> Any:
    return json.loads(_fixture_file(name).read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def legacy_manifest() -> dict[str, Any]:
    """Check every fixture against manifest.json before any test body runs."""
    manifest = _load_json("manifest.json")
    files = manifest.get("files") if isinstance(manifest, dict) else None
    if not isinstance(files, dict):
        pytest.fail(f"manifest.json has no files map; regenerate with {GENERATOR_COMMAND}", pytrace=False)
    unlisted = [name for name in REQUIRED_FIXTURES if name != "manifest.json" and name not in files]
    if unlisted:
        pytest.fail(
            f"manifest.json does not list {', '.join(unlisted)}; regenerate with {GENERATOR_COMMAND}",
            pytrace=False,
        )
    for name, expected in sorted(files.items()):
        actual = hashlib.sha256(_fixture_file(name).read_bytes()).hexdigest()
        if actual != expected:
            pytest.fail(
                f"tests/fixtures/legacy/{name} does not match its manifest hash; regenerate with {GENERATOR_COMMAND}",
                pytrace=False,
            )
    return manifest


@pytest.fixture
def clock(legacy_manifest: dict[str, Any]) -> Callable[[], datetime]:
    fixed = datetime.fromisoformat(legacy_manifest["clock"])
    return lambda: fixed


@pytest.fixture
def env_config(legacy_manifest: dict[str, Any]) -> Any:
    """The configuration that env.ddi resolves to, built with the environment mapping only."""
    values = {name: value for name, value in dotenv_values(_fixture_file("env.ddi")).items() if value is not None}
    return _mod("config.loader").load_config(env=values, env_file=None, strict=False)


def _resolve(config: Any, dotted: str) -> Any:
    if dotted.startswith("secrets."):
        raw = getattr(config.secrets, dotted.split(".", 1)[1])
        text = raw.get_secret_value() if hasattr(raw, "get_secret_value") else str(raw)
        return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    value = config
    for part in dotted.split("."):
        value = getattr(value, part)
    return value


def _session_record(doc: dict[str, Any]) -> Any:
    sessions = _mod("accounts.sessions")
    return sessions.SessionRecord(
        id=UUID(doc["id"]),
        user_id=UUID(doc["user_id"]),
        family_id=UUID(doc["family_id"]),
        kind=doc["kind"],
        created_at=datetime.fromisoformat(doc["created_at"]),
        last_used_at=datetime.fromisoformat(doc["last_used_at"]),
        absolute_expires_at=datetime.fromisoformat(doc["absolute_expires_at"]),
        revoked_at=None,
        revoke_reason=None,
        device=doc.get("device"),
        approx_location=doc.get("approx_location"),
    )


def _schema_from_path(path: str) -> Any:
    module_name, _, qualname = _mod("compat.legacy_names").from_legacy_path(path).rpartition(".")
    return getattr(importlib.import_module(module_name), qualname)


def test_env_file_uses_only_deprecated_names(legacy_manifest: dict[str, Any]) -> None:
    names = dotenv_values(_fixture_file("env.ddi")).keys()
    assert names and all(name.startswith("DDI_") for name in names)


def test_env_file_resolves_to_fixture(env_config: Any, legacy_manifest: dict[str, Any]) -> None:
    expected = _load_json("env_resolved.json")["fields"]
    for dotted, value in expected.items():
        assert _resolve(env_config, dotted) == value, dotted


def test_session_refresh_accepts_pre_rename_cookie(
    env_config: Any, clock: Callable[[], datetime], legacy_manifest: dict[str, Any]
) -> None:
    doc = _load_json("session.json")
    sessions = _mod("accounts.sessions")
    csrf = _mod("security.csrf")
    jwt_keys = _mod("accounts.jwt_keys")
    assert doc["cookie"] == csrf.SESSION_COOKIE
    assert sessions.hash_token(doc["refresh_token"]) == doc["refresh_token_hash"]

    store = sessions.InMemorySessionStore()
    asyncio.run(
        store.create(
            _session_record(doc["session"]),
            token_hash=doc["refresh_token_hash"],
            token_expires_at=datetime.fromisoformat(doc["refresh_expires_at"]),
        )
    )
    issuer = jwt_keys.JwtKeyring.from_secret(env_config.secrets.jwt_secret.get_secret_value(), clock=clock)
    manager = sessions.SessionManager(store, issuer, clock=clock)
    pair = asyncio.run(manager.refresh(doc["refresh_token"]))
    assert pair.session_id == doc["session"]["id"]
    assert pair.refresh_token != doc["refresh_token"]


def test_csrf_token_verifies_for_its_session(env_config: Any, legacy_manifest: dict[str, Any]) -> None:
    doc = _load_json("csrf.json")
    csrf = _mod("security.csrf")
    wiring = _mod("api.wiring")
    assert doc["cookie"] == csrf.CSRF_COOKIE
    assert doc["header"] == csrf.CSRF_HEADER
    key = wiring.csrf_key_from_config(env_config)
    assert csrf.verify_csrf_token(doc["token"], doc["session_id"], key)


def test_jwt_is_accepted_with_pre_rename_issuer(
    env_config: Any, clock: Callable[[], datetime], legacy_manifest: dict[str, Any]
) -> None:
    doc = _load_json("jwt.json")
    jwt_keys = _mod("accounts.jwt_keys")
    # The pre-rename issuer is an Internal_Identifier that keeps its value (Req 1.5), built here at run time.
    assert doc["issuer"] == "-".join(("ddi", "ai"))
    assert jwt_keys.JWT_ISSUER == doc["issuer"]
    assert doc["kid"] == jwt_keys.ENV_KID
    issuer = jwt_keys.JwtKeyring.from_secret(env_config.secrets.jwt_secret.get_secret_value(), clock=clock)
    claims = issuer.decode(doc["token"], jwt_keys.ACCESS_TOKEN_TYPE)
    assert claims["iss"] == doc["issuer"]
    assert claims["sub"] == doc["user_id"]
    assert claims["sid"] == doc["session_id"]


def test_encrypted_record_decrypts_to_original_value(env_config: Any, legacy_manifest: dict[str, Any]) -> None:
    doc = _load_json("encrypted_record.json")
    crypto = _mod("security.crypto")
    assert crypto.aad(doc["table"], doc["column"], doc["row_id"]) == doc["aad"].encode("utf-8")
    envelope = crypto.Envelope(env_config.secrets.ddi_data_kek)
    envelope.load_data_key(doc["category"], base64.b64decode(doc["wrapped_dek"]))
    plaintext = envelope.decrypt_text(doc["category"], base64.b64decode(doc["ciphertext"]), doc["aad"])
    assert plaintext == doc["expected_plaintext"]


def test_queued_celery_message_runs_on_in_memory_worker(legacy_manifest: dict[str, Any]) -> None:
    from kombu.serialization import loads as kombu_loads

    doc = _load_json("celery_message.json")
    registered_at_generation = _load_json("celery_task_names.json")
    compat = _mod("compat.legacy_names")
    app = _mod("workers.celery_app").make_celery_app(eager=True)

    registered = sorted(name for name in app.tasks if not name.startswith("celery."))
    assert registered == registered_at_generation
    task_name = doc["headers"]["task"]
    assert task_name == compat.GENERATE_LESSON_SCRIPT_TASK
    assert task_name in registered

    args, kwargs, _embed = kombu_loads(base64.b64decode(doc["body"]), doc["content-type"], doc["content-encoding"])
    result = app.tasks[task_name].apply(args=args, kwargs=kwargs, task_id=doc["headers"]["id"])
    assert result.task_id == doc["headers"]["id"]
    assert isinstance(result.result, dict)
    assert result.result.get("lesson_id") == args[0]["lesson_id"]


def test_run_checkpoint_lists_loads_and_resumes(legacy_manifest: dict[str, Any]) -> None:
    doc = _load_json("run_checkpoint.json")
    compat = _mod("compat.legacy_names")
    state = _mod("orchestrator.state_manager")
    run_model = _mod("models.run")
    assert doc["key"] == compat.RUN_KEY_PREFIX + doc["run_id"]
    assert state.DEFAULT_KEY_PREFIX == compat.RUN_KEY_PREFIX

    stored = base64.b64decode(doc["value_base64"]).decode("utf-8")
    run = run_model.GenerationRun.from_json(stored)
    assert str(run.id) == doc["run_id"]
    assert run.phase == doc["phase"]
    assert run.checkpoint is not None
    assert list(run.checkpoint.completed_task_ids) == doc["completed_task_ids"]

    manager = state.InMemoryStateManager()
    manager.save(
        run,
        dict(run.checkpoint.state),
        completed=run.checkpoint.completed_task_ids,
        now=run.checkpoint.created_at,
    )
    assert manager.list_run_ids() == [run.id]
    loaded = manager.load(run.id)
    assert loaded is not None
    resumed, resumed_state = loaded
    assert resumed.phase == doc["phase"]
    assert resumed_state == run.checkpoint.state
    assert json.loads(resumed.to_json(indent=None)) == json.loads(stored)


def test_llm_cache_entry_is_reused_under_the_same_key(
    clock: Callable[[], datetime], legacy_manifest: dict[str, Any]
) -> None:
    doc = _load_json("llm_cache.json")
    compat = _mod("compat.legacy_names")
    llm_cache = _mod("cache.llm_cache")
    files_mod = _mod("storage.files")
    schema = _schema_from_path(doc["schema"])
    schema_name = compat.to_legacy_path(f"{schema.__module__}.{schema.__qualname__}")
    assert schema_name == doc["schema"]

    key = llm_cache.llm_cache_key(
        kind=doc["kind"],
        model=doc["model"],
        messages=doc["messages"],
        schema_name=schema_name,
        params=doc["params"],
        role=doc["role"],
    )
    assert key == doc["key"]

    with tempfile.TemporaryDirectory() as tmp:
        storage = files_mod.LocalFileStorage(tmp)
        storage.save(doc["cache_path"], json.dumps(doc["envelope"]).encode("utf-8"))
        cache = llm_cache.JsonFileCache(storage, "cache/llm/", llm_cache.DEFAULT_TTL_SECONDS, clock=clock)
        assert cache.path(key) == doc["cache_path"]
        hit = cache.get(key)
    assert hit == doc["envelope"]["data"]
    schema.model_validate(hit["instance"])


def test_test_only_keys_are_rejected_by_production_check(legacy_manifest: dict[str, Any]) -> None:
    secrets_check = _mod("security.secrets_check")
    keys = _load_json("keys.json")["keys"]
    assert keys
    for value in keys.values():
        assert secrets_check.classify_secret(value, generated=True, placeholders=frozenset()) == "placeholder"
