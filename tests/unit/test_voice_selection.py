"""Choosing the narration voice: ``resume --voice-profile`` and ``voice.default_profile_id``.

In-memory store, placeholder phases: no Redis, database, LLM or voice provider.
"""

from __future__ import annotations

import pytest

from ddi_ai.config.loader import load_config
from ddi_ai.orchestrator.agent import OrchestratorAgent, is_stock_voice, main
from ddi_ai.orchestrator.state_manager import InMemoryStateManager

PID = "0b6f3c1e-8a5d-4c2e-9f1a-2d3c4b5a6e7f"


def _config(default: str | None = None, **env: str):
    if default is not None:
        env["DDI__VOICE__DEFAULT_PROFILE_ID"] = default
    return load_config("test", env=env)


# ------------------------------------------------------------------ resume


def test_resume_with_voice_profile_replaces_and_persists_it():
    store = InMemoryStateManager()
    agent = OrchestratorAgent(_config(), state_manager=store)
    first = agent.generate_course("Docker", mode="auto", extra_params={"lesson_ids": ["s01e01"]})
    assert first.run.status == "completed" and first.run.params["voice_profile_id"] is None

    result = agent.resume(first.run.id, resume_from="execute", voice_profile_id=PID)
    assert result.run.status == "completed"
    assert result.run.params["voice_profile_id"] == PID
    assert result.run.params["lesson_ids"] == ["s01e01"]  # other params untouched
    assert store.load(first.run.id)[0].params["voice_profile_id"] == PID
    assert any(e.message == f"voice profile set to {PID}" for e in result.run.logs)

    # None keeps the voice; "stock" clears it.
    kept = agent.resume(first.run.id, resume_from="execute")
    assert kept.run.params["voice_profile_id"] == PID
    cleared = agent.resume(first.run.id, resume_from="execute", voice_profile_id="stock")
    assert cleared.run.params["voice_profile_id"] is None
    assert store.load(first.run.id)[0].params["voice_profile_id"] is None


def test_cli_resume_voice_profile_flag_reaches_the_run():
    store = InMemoryStateManager()
    config = _config()
    run = OrchestratorAgent(config, state_manager=store).generate_course("Docker", mode="auto").run
    argv = ["--resume", str(run.id), "--resume-from", "execute", "--voice-profile", PID]
    assert main(argv, config=config, state_manager=store) == 0
    assert store.load(run.id)[0].params["voice_profile_id"] == PID
    assert main([*argv[:-1], "STOCK"], config=config, state_manager=store) == 0
    assert store.load(run.id)[0].params["voice_profile_id"] is None


# ------------------------------------------------------------------ default profile


def test_default_profile_id_used_when_none_given():
    config = _config(PID)
    assert config.voice.default_profile_id == PID
    agent = OrchestratorAgent(config)

    run = agent.generate_course("Docker", mode="auto").run
    assert run.params["voice_profile_id"] == PID
    assert any(e.message == f"using default voice profile {PID}" for e in run.logs)

    assert agent.generate_course("Docker", mode="auto", voice_profile_id="other").run.params[
        "voice_profile_id"] == "other"
    stock = agent.generate_course("Docker", mode="auto", voice_profile_id="stock").run
    assert stock.params["voice_profile_id"] is None
    assert not any("default voice profile" in e.message for e in stock.logs)


def test_default_profile_id_is_off_by_default_and_stock_means_none():
    assert _config().voice.default_profile_id is None
    assert _config("stock").voice.default_profile_id is None
    assert _config("").voice.default_profile_id is None
    assert OrchestratorAgent(_config()).generate_course("Docker", mode="auto").run.params["voice_profile_id"] is None
    assert is_stock_voice("Stock") and is_stock_voice("") and not is_stock_voice(None) and not is_stock_voice(PID)


def test_api_generate_uses_default_profile(tmp_path):
    pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")
    from tests.unit.api_helpers import SECRET, build_env

    config = load_config(
        "test", env={"JWT_SECRET": SECRET, "DDI__VOICE__DEFAULT_PROFILE_ID": PID},
        overrides={"api": {"ws_poll_interval_seconds": 0.01}},
    )
    env = build_env(tmp_path, config)
    user = env.add_user("a@example.com", "lecturer")
    r = env.client.post("/api/courses/generate", json={"program": "Docker", "mode": "auto"}, headers=env.auth(user))
    assert r.status_code == 202, r.text
    (request,) = env.launcher.launched
    assert request.voice_profile_id == PID
    run = env.client.get(f"/api/runs/{r.json()['run_id']}", headers=env.auth(user)).json()
    assert run["params"]["voice_profile_id"] == PID
