"""Fatal LLM account errors (no credit / bad key) stop script dispatch and are shown by the CLI.

No network, LLM, Redis or ffmpeg.
"""

from __future__ import annotations

import pytest
from rich.console import Console

from ddi_ai.cli.main import account_error_message, print_account_error
from ddi_ai.llm.errors import LLMAccountError
from ddi_ai.models.run import GenerationRun
from ddi_ai.workers.scripts import (
    LocalScriptExecutor,
    ScriptDispatcher,
    account_error_payload,
    failure_result,
)

NO_CREDIT = "Anthropic API credit balance is too low; add credits at https://console.anthropic.com/settings/billing"


def test_job_reports_account_error_and_dispatch_stops() -> None:
    seen: list[str] = []

    async def runner(payload, *, llm_factory=None):
        seen.append(payload["lesson_id"])
        exc = LLMAccountError(NO_CREDIT, kind="billing", provider="anthropic")
        return failure_result(payload["lesson_id"], f"LLMAccountError: {exc}", retryable=False,
                              account_error=account_error_payload(exc))

    dispatcher = ScriptDispatcher(LocalScriptExecutor(concurrency=1, job_runner=runner), batch_size=1, max_retries=2)
    report = dispatcher.dispatch([{"lesson_id": f"s01e0{i}"} for i in range(1, 4)])
    assert seen == ["s01e01"]  # no retry, no further batches
    assert report.skipped == ["s01e02", "s01e03"]
    with pytest.raises(LLMAccountError, match="credit balance is too low") as info:
        report.raise_for_account_error()
    assert info.value.kind == "billing" and info.value.provider == "anthropic"


def _failed_run(error: str) -> GenerationRun:
    run = GenerationRun(program_name="Docker", phase="execute")
    run.status = "failed"
    run.error = error
    return run


def test_cli_prints_account_error_with_resume_command() -> None:
    run = _failed_run(f"LLMAccountError: {NO_CREDIT}")
    console = Console(record=True, width=200, color_system=None)
    assert print_account_error(console, run) is True
    text = console.export_text()
    assert "LLM provider account problem" in text
    assert NO_CREDIT in text
    assert f"ddi resume {run.id}" in text


def test_cli_ignores_other_failures() -> None:
    run = _failed_run("RuntimeError: boom")
    assert account_error_message(run) is None
    console = Console(record=True, width=200, color_system=None)
    assert print_account_error(console, run) is False
    assert console.export_text() == ""
