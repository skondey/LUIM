"""Choosing the narration voice: ``resume --voice-profile``, ``voice.default_profile_id``
and the ``ddi`` CLI's profile-name lookup.

In-memory store, placeholder phases, fake profile fetch: no Redis, database, LLM or voice provider.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID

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


# ------------------------------------------------------------------ CLI: profile names

ACTIVE_ID = UUID("11111111-2222-4333-8444-555555555555")
OTHER_ID = UUID("66666666-7777-4888-9999-aaaaaaaaaaaa")


def _profile(name: str, status: str = "active", pid: UUID = ACTIVE_ID, version: int = 1):
    return SimpleNamespace(id=pid, name=name, status=status, version=version)


@pytest.fixture
def cli_with_voices(monkeypatch):
    """The ddi CLI with a fake profile fetch and a recording orchestrator."""
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from ddi_ai.cli import main as cli

    profiles: list = []
    fetches: list[bool] = []
    calls: list[list[str]] = []

    async def fetch(include_all: bool = False):
        fetches.append(include_all)
        return list(profiles)

    def orchestrator(argv, *, approval=None, progress=None):
        calls.append(list(argv))
        return 0

    monkeypatch.setattr(cli, "_fetch_voices", fetch)
    monkeypatch.setattr(cli, "_orchestrator_main", orchestrator)
    return SimpleNamespace(cli=cli, runner=CliRunner(), profiles=profiles, fetches=fetches, calls=calls)


def test_match_voice_profile_by_name_is_case_insensitive_and_trimmed():
    from ddi_ai.cli.main import match_voice_profile

    chosen = _profile("Authos Voice01")
    profiles = [_profile("Jane", pid=OTHER_ID), chosen]
    assert match_voice_profile(profiles, "  authos voice01 ") is chosen
    # An inactive older version with the same name does not make it ambiguous.
    assert match_voice_profile([_profile("Authos Voice01", "revoked", OTHER_ID), chosen], "AUTHOS VOICE01") is chosen


def test_match_voice_profile_errors():
    from ddi_ai.cli.main import VoiceSelectionError, match_voice_profile

    profiles = [_profile("Jane"), _profile("Bob", "pending_verification", OTHER_ID)]
    with pytest.raises(VoiceSelectionError, match=r"available: 'Jane' \(active\), 'Bob' \(pending_verification\)"):
        match_voice_profile(profiles, "Nobody")
    with pytest.raises(VoiceSelectionError, match="there are no voice profiles"):
        match_voice_profile([], "Nobody")
    with pytest.raises(VoiceSelectionError, match="voice profile 'Bob' is pending_verification; activate it in the dashboard"):
        match_voice_profile(profiles, "bob")
    twins = [_profile("Jane", version=1), _profile("Jane", pid=OTHER_ID, version=2)]
    with pytest.raises(VoiceSelectionError, match="pass the profile id") as info:
        match_voice_profile(twins, "jane")
    assert str(ACTIVE_ID) in str(info.value) and str(OTHER_ID) in str(info.value)


def test_match_voice_profile_version_errors():
    from ddi_ai.cli.main import VoiceSelectionError, match_voice_profile

    v1 = _profile("kondeysvoice", version=1)
    with pytest.raises(VoiceSelectionError, match=r"has no version 3; available versions: 1 \(active\)"):
        match_voice_profile([v1], "kondeysvoice@3")
    with pytest.raises(VoiceSelectionError, match="asks for version 1 but --voice-version is 2"):
        match_voice_profile([v1], "kondeysvoice@1", version=2)
    # A profile literally named "x@1" is matched by name, not read as version syntax.
    literal = _profile("team@1", pid=OTHER_ID, version=4)
    assert match_voice_profile([literal], "team@1") is literal


def test_make_resolves_name_at_version(cli_with_voices):
    env = cli_with_voices
    env.profiles.extend([_profile("kondeysvoice", version=1), _profile("kondeysvoice", pid=OTHER_ID, version=2)])
    result = env.runner.invoke(env.cli.app, ["make", "Docker", "--voice-profile", "kondeysvoice@2"])
    assert result.exit_code == 0, result.output
    argv = env.calls[0]
    assert argv[argv.index("--voice-profile") + 1] == str(OTHER_ID)
    assert f"using voice profile 'kondeysvoice' v2 ({OTHER_ID})" in result.output


def test_make_and_resume_resolve_voice_name_to_id(cli_with_voices):
    env = cli_with_voices
    env.profiles.append(_profile("Authos Voice01"))
    result = env.runner.invoke(env.cli.app, ["make", "Docker", "--voice-profile", "Authos Voice01"])
    assert result.exit_code == 0, result.output
    assert f"using voice profile 'Authos Voice01' ({ACTIVE_ID})" in result.output
    argv = env.calls[0]
    assert argv[argv.index("--voice-profile") + 1] == str(ACTIVE_ID)
    assert env.fetches == [True]  # all statuses, so inactive matches can be reported

    run_id = "12345678-1234-5678-1234-567812345678"
    result = env.runner.invoke(
        env.cli.app, ["resume", run_id, "--from", "execute", "--voice-profile", "authos voice01", "--yes"])
    assert result.exit_code == 0, result.output
    argv = env.calls[1]
    assert argv[argv.index("--voice-profile") + 1] == str(ACTIVE_ID)


def test_ids_and_stock_skip_the_lookup(cli_with_voices):
    env = cli_with_voices
    assert env.runner.invoke(env.cli.app, ["make", "Docker", "--voice-profile", PID]).exit_code == 0
    assert env.runner.invoke(env.cli.app, ["make", "Docker", "--voice-profile", "Stock"]).exit_code == 0
    assert env.fetches == []
    assert env.calls[0][env.calls[0].index("--voice-profile") + 1] == PID
    assert env.calls[1][env.calls[1].index("--voice-profile") + 1] == "Stock"


@pytest.mark.parametrize(
    ("profiles", "expected"),
    [
        ([_profile("Jane")], "available: 'Jane' (active)"),
        ([_profile("Authos Voice01", "revoked")], "voice profile 'Authos Voice01' is revoked; activate it"),
        ([_profile("Authos Voice01"), _profile("authos voice01", pid=OTHER_ID, version=2)], "pass the profile id"),
    ],
)
def test_unresolvable_voice_name_is_a_usage_error(cli_with_voices, profiles, expected):
    env = cli_with_voices
    env.profiles.extend(profiles)
    result = env.runner.invoke(env.cli.app, ["make", "Docker", "--voice-profile", "Authos Voice01"])
    assert result.exit_code == env.cli.EXIT_USAGE, result.output
    assert expected in " ".join(result.output.split())
    assert env.calls == []


def test_voice_name_lookup_db_down_hides_the_message(cli_with_voices, monkeypatch):
    env = cli_with_voices

    async def boom(include_all: bool = False):
        raise OSError("postgresql://user:secret@host/db")

    monkeypatch.setattr(env.cli, "_fetch_voices", boom)
    result = env.runner.invoke(env.cli.app, ["make", "Docker", "--voice-profile", "Authos Voice01"])
    assert result.exit_code == env.cli.EXIT_FAILURE
    assert "database unreachable (OSError)" in result.output and "secret" not in result.output
    assert env.calls == []
