"""Unit tests for the demo executor (task 17.1; Req 4.3). Fake container backend, no Docker."""

from __future__ import annotations

import json

import pytest

from ddi_ai.demo.executor import (
    REDACTED,
    CastWriter,
    DemoExecutionError,
    DemoExecutor,
    parse_cast,
    redact,
    redact_env,
)
from ddi_ai.sandbox.backend import SandboxBackendError
from ddi_ai.sandbox.models import ExecResult
from tests.unit.test_sandbox_manager import T0, Clock, FakeBackend, make_manager, template_spec


def shell_of(cmd) -> str:
    """The user command inside the manager's `timeout N /bin/sh -c <wrapped>` argv."""
    return cmd[-1]


def replies(table: dict[str, ExecResult]):
    def reply(cmd):
        script = shell_of(cmd)
        for needle, result in table.items():
            if needle in script:
                return result
        return ExecResult("", "", 0, 0.01)

    return reply


def run(commands, table, **kwargs):
    backend = FakeBackend()
    backend.exec_reply = replies(table)
    manager = make_manager(backend)
    handle = manager.create_sandbox(template_spec("linux-shell"))
    rec = DemoExecutor(manager, clock=Clock(T0), **kwargs).record(handle, commands, title="demo")
    return rec, backend


def typed(events) -> str:
    return "".join(data for _, _, data in events)


def test_cast_header_and_monotonic_events():
    rec, backend = run(
        ["echo hi", "ls"],
        {"echo hi": ExecResult("hi\n", "", 0, 0.2), "ls": ExecResult("a.txt\nb.txt\n", "", 0, 0.1)},
    )
    header, events = parse_cast(rec.cast)
    assert header["version"] == 2 and header["width"] == 100 and header["height"] == 30
    assert header["timestamp"] == int(T0.timestamp())
    assert header["env"] == {"SHELL": "/bin/sh", "TERM": "xterm-256color"}
    assert all(kind == "o" for _, kind, _ in events)
    times = [t for t, _, _ in events]
    assert times == sorted(times) and times[0] == 0.0
    text = typed(events)
    assert "$ echo hi\r\nhi\r\n$ ls\r\na.txt\r\nb.txt\r\n$ " == text
    assert rec.duration_seconds == times[-1]
    # Real exec via the manager: timeout-wrapped sh -c, user command inside, cwd carried over.
    assert backend.execs[0]["cmd"][:4] == ["timeout", "60", "/bin/sh", "-c"]
    assert "echo hi" in backend.execs[0]["cmd"][-1] and "/tmp/.ddi_demo_cwd" in backend.execs[0]["cmd"][-1]


def test_timing_markers_per_command_follow_the_cast():
    rec, _ = run(["sleep 100", "echo done"], {"sleep": ExecResult("", "", 0, 100.0), "echo": ExecResult("done\n", "", 0, 0.1)})
    a, b = rec.commands
    assert a.cast_start < a.cast_typed < a.cast_output <= a.cast_end <= b.cast_start < b.cast_end
    assert a.duration_seconds == 100.0  # real duration kept
    assert a.cast_output - a.cast_typed == pytest.approx(3.0)  # dead air capped at max_wait_seconds
    assert not rec.failed and rec.review_reasons == []


def test_failed_command_recorded_honestly_and_later_commands_skipped():
    rec, backend = run(
        ["cat missing.txt", "echo after"],
        {"missing.txt": ExecResult("", "cat: can't open 'missing.txt': No such file or directory\n", 1, 0.05)},
    )
    first, second = rec.commands
    assert first.failed and first.exit_code == 1 and first.status == "failed"
    assert "No such file" in first.stderr
    assert second.skipped and not second.failed and second.exit_code is None
    assert len(backend.execs) == 1  # the skipped command was never run, nothing faked
    text = typed(parse_cast(rec.cast)[1])
    assert "No such file" in text and "echo after" not in text
    assert rec.failed and any("exit code 1" in r for r in rec.review_reasons)
    assert any("not run" in r for r in rec.review_reasons)


def test_continue_after_failure_when_asked():
    rec, backend = run(
        ["false", "echo after"],
        {"false": ExecResult("", "", 1, 0.01), "after": ExecResult("after\n", "", 0, 0.01)},
        stop_on_failure=False,
    )
    assert [c.status for c in rec.commands] == ["failed", "ok"] and len(backend.execs) == 2


def test_backend_error_and_timeout_are_failures():
    backend = FakeBackend()

    def reply(cmd):
        if "boom" in shell_of(cmd):
            raise SandboxBackendError("exec failed")
        return ExecResult("", "", 124, 60.0, timed_out=True)

    backend.exec_reply = reply
    manager = make_manager(backend)
    handle = manager.create_sandbox(template_spec("linux-shell"))
    ex = DemoExecutor(manager, stop_on_failure=False)
    rec = ex.record(handle, ["boom", "sleep 999"])
    assert rec.commands[0].status == "error" and "exec failed" in rec.commands[0].error
    assert rec.commands[1].status == "timed_out" and rec.commands[1].failed


def test_secrets_are_redacted_in_command_and_output():
    leaked = (
        "API_KEY=sk-abcdefghijklmnopqrstuvwxyz123456\n"
        "Authorization: Bearer abcdef0123456789abcdef\n"
        "aws AKIAABCDEFGHIJKLMNOP\n"
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----\n"
    )
    rec, _ = run(
        ["export DB_PASSWORD=hunter2 && env", "curl https://admin:s3cret@example.com"],
        {"env": ExecResult(leaked, "", 0, 0.1), "curl": ExecResult("ok\n", "", 0, 0.1)},
    )
    text = typed(parse_cast(rec.cast)[1])
    for secret in ("hunter2", "sk-abcdef", "abcdef0123456789abcdef", "AKIAABCDEFGHIJKLMNOP", "MIIEow", "s3cret"):
        assert secret not in text
        assert secret not in json.dumps([c.to_dict() for c in rec.commands])
    assert REDACTED in text and "https://admin:[REDACTED]@example.com" in text


def test_redact_keeps_ordinary_text():
    plain = "Basic container concepts: run, ps, PWD=/workspace, docker login --password-stdin"
    assert redact(plain) == plain
    assert redact_env({"GITHUB_TOKEN": "x", "TERM": "xterm"}) == {"GITHUB_TOKEN": REDACTED, "TERM": "xterm"}


def test_empty_command_list_rejected():
    backend = FakeBackend()
    manager = make_manager(backend)
    handle = manager.create_sandbox(template_spec("linux-shell"))
    with pytest.raises(DemoExecutionError):
        DemoExecutor(manager).record(handle, ["  ", ""])


def test_cast_writer_refuses_backwards_time():
    w = CastWriter(timestamp=0)
    w.output(1.0, "a")
    with pytest.raises(ValueError):
        w.output(0.5, "b")


def test_markers_ordered_for_mixed_outputs_and_durations():
    runs = [
        ("echo a", "a\n", 0, 0.0),
        ("true", "", 0, 0.0),  # no output
        ("printf x", "x", 0, 12.5),  # no trailing newline, slow
        ("false", "", 1, 0.3),
        ("echo \u00e9\u4e2d", "\u00e9\u4e2d\r\n", 0, 0.1),  # non-ASCII, CRLF output
    ]
    queue = list(runs)

    def reply(cmd):
        _, out, code, duration = queue.pop(0)
        return ExecResult(out, "", code, duration)

    backend = FakeBackend()
    backend.exec_reply = reply
    manager = make_manager(backend)
    handle = manager.create_sandbox(template_spec("linux-shell"))
    rec = DemoExecutor(manager, stop_on_failure=False).record(handle, [r[0] for r in runs])
    _, events = parse_cast(rec.cast)
    times = [t for t, _, _ in events]
    assert times == sorted(times)
    marks = [m for c in rec.commands for m in (c.cast_start, c.cast_typed, c.cast_output, c.cast_end)]
    assert marks == sorted(marks) and marks[-1] <= times[-1] + 1e-6
    assert [c.exit_code for c in rec.commands] == [r[2] for r in runs]
