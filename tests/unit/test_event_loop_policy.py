"""Windows entry points switch asyncio to a SelectorEventLoop policy (psycopg async)."""

from __future__ import annotations

import asyncio
import types
from typing import Any

import pytest

from ddi_ai.utils import proactor


class FakePolicy:
    pass


@pytest.fixture
def policy_calls(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Record set_event_loop_policy calls; the current policy is the default one (not FakePolicy)."""
    calls: list[Any] = []
    monkeypatch.setattr(asyncio, "WindowsSelectorEventLoopPolicy", FakePolicy, raising=False)
    monkeypatch.setattr(asyncio, "set_event_loop_policy", calls.append)
    return calls


def _set_platform(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    monkeypatch.setattr(proactor, "sys", types.SimpleNamespace(platform=platform))


def test_win32_sets_selector_policy_once(monkeypatch: pytest.MonkeyPatch, policy_calls: list[Any]) -> None:
    _set_platform(monkeypatch, "win32")

    assert proactor.use_selector_event_loop_on_windows() is True

    assert len(policy_calls) == 1
    assert isinstance(policy_calls[0], FakePolicy)


def test_win32_is_idempotent_when_policy_already_selector(
    monkeypatch: pytest.MonkeyPatch, policy_calls: list[Any]
) -> None:
    _set_platform(monkeypatch, "win32")
    monkeypatch.setattr(asyncio, "get_event_loop_policy", lambda: FakePolicy())

    assert proactor.use_selector_event_loop_on_windows() is True

    assert policy_calls == []


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_other_platforms_leave_policy_alone(
    monkeypatch: pytest.MonkeyPatch, policy_calls: list[Any], platform: str
) -> None:
    _set_platform(monkeypatch, platform)

    assert proactor.use_selector_event_loop_on_windows() is False

    assert policy_calls == []


def test_cli_subcommands_install_selector_policy(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    typer_testing = pytest.importorskip("typer.testing")
    from ddi_ai.cli import main as cli
    from ddi_ai.storage.files import LocalFileStorage

    calls: list[str] = []
    monkeypatch.setattr(cli, "use_selector_event_loop_on_windows", lambda: calls.append("selector"))
    monkeypatch.setattr(cli, "_get_storage", lambda: LocalFileStorage(tmp_path))

    result = typer_testing.CliRunner().invoke(cli.app, ["list", "courses"])

    assert result.exit_code == 0, result.output
    assert calls == ["selector"]
