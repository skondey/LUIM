"""Deprecated ``ddi`` alias: Property 49 (Requirements 34.2, 34.3).

The alias must write its deprecation line once, before it runs the luim command, and must leave
argv, standard output and the exit status to that command. The luim ``main`` is replaced with a
fake that records what it sees, so no real command runs.
"""

from __future__ import annotations

import io
import string
import sys
from typing import Any

import click
import pytest
import typer.main
from hypothesis import given, settings
from hypothesis import strategies as st

import ddi_ai.cli.legacy_alias as legacy_alias
import ddi_ai.cli.main as luim_cli


def _command_tree_tokens() -> tuple[str, ...]:
    """Every command name and option flag in the luim command tree (typer builds click commands)."""
    tokens: set[str] = set()
    pending: list[click.Command] = [typer.main.get_command(luim_cli.app)]
    while pending:
        command = pending.pop()
        for param in command.params:
            if isinstance(param, click.Option):
                tokens.update(param.opts)
        if isinstance(command, click.Group):
            for name, subcommand in command.commands.items():
                tokens.add(name)
                pending.append(subcommand)
    return tuple(sorted(tokens))


COMMAND_TOKENS = _command_tree_tokens()
ARG_CHARS = string.ascii_letters + string.digits + "-_./=:"

argv_tokens = st.one_of(
    st.sampled_from(COMMAND_TOKENS),
    st.text(alphabet=ARG_CHARS, max_size=12),
)
argv_lists = st.lists(argv_tokens, max_size=6)
output_text = st.text(max_size=80)
# None: luim returns normally. An int: luim exits with that status.
exit_codes = st.one_of(st.none(), st.integers(min_value=0, max_value=3))


# Feature: luim-rebrand-and-custom-branding, Property 49: Deprecated CLI alias
@settings(max_examples=100, deadline=None)
@given(argv=argv_lists, out_text=output_text, err_text=output_text, exit_code=exit_codes)
def test_property_49_alias_writes_one_deprecation_line_then_runs_luim(
    argv: list[str], out_text: str, err_text: str, exit_code: int | None
) -> None:
    """**Validates: Requirements 34.2, 34.3**"""
    stdout, stderr = io.StringIO(), io.StringIO()
    seen: dict[str, Any] = {}

    def fake_luim_main() -> None:
        seen["argv"] = list(sys.argv)
        seen["stderr_before"] = stderr.getvalue()
        stdout.write(out_text)
        stderr.write(err_text)
        if exit_code is not None:
            raise SystemExit(exit_code)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "argv", ["ddi", *argv])
        patch.setattr(sys, "stdout", stdout)
        patch.setattr(sys, "stderr", stderr)
        patch.setattr(luim_cli, "main", fake_luim_main)
        try:
            legacy_alias.main()
            status: Any = None
        except SystemExit as exc:
            status = exc.code

    # The deprecation line is written once, before the luim command starts.
    assert seen["stderr_before"] == legacy_alias.DEPRECATION_LINE + "\n"
    assert stderr.getvalue() == legacy_alias.DEPRECATION_LINE + "\n" + err_text
    # argv, standard output and the exit status all come from the luim command.
    assert seen["argv"] == ["ddi", *argv]
    assert stdout.getvalue() == out_text
    assert status == exit_code
