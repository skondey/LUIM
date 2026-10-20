"""Property test for sanitised error responses (Req 19.7).

A tiny FastAPI app with :func:`install_error_handlers` has one route that
raises whatever exception the current example built: an :class:`ApiError`, an
``HTTPException`` or an arbitrary unhandled exception. Messages are assembled
from plain words plus hostile fragments: POSIX / Windows / UNC / relative
paths, SQL statements and driver errors, Python and JVM tracebacks, and the
configured secret values (bare, quoted, embedded in a word or as ``token=``).

The checks are independent of ``errors.py``'s own regexes: no body string may
contain a ``/`` or ``\\`` (nothing in a safe body needs one), any generated
path, SQL keyword, traceback marker or configured secret.
"""

from __future__ import annotations

import re
import string
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.security.errors import (
    DEFAULT_CODES,
    DEFAULT_MESSAGES,
    ApiError,
    default_code,
    install_error_handlers,
)

STATUSES = (400, 401, 402, 403, 404, 405, 409, 410, 413, 415, 422, 429, 500, 502, 503, 504)
UNHANDLED_TYPES = (RuntimeError, ValueError, OSError, KeyError, TypeError, LookupError)
ENVELOPE_KEYS = {"error", "message", "fields", "plan", "retry_after_s"}

# Plain words carry no digits, slashes, SQL keywords or sensitive key names, so
# anything of that kind in a response can only have come from a leak.
WORDS = (
    "voice", "provider", "unavailable", "lesson", "checkout", "failed", "while",
    "loading", "course", "upload", "rejected", "quota", "exceeded", "retry",
    "later", "config", "missing", "stripe", "webhook", "worker", "timeout", "storage",
)
SEPARATORS = (" ", ", ", "; ", ": ", " - ", "\n")
WRAPPERS = (("", ""), ("'", "'"), ('"', '"'), ("(", ")"))
TABLES = ("users", "sessions", "orders", "entitlements")
COLUMNS = ("id", "email", "password_hash", "plan")
FUNCS = ("handler", "get_course", "checkout", "run")
EXTS = ("py", "env", "yaml", "json", "db", "wav", "log", "txt")

_SQL_LEAK_RE = re.compile(
    r"\b(?:select|insert|update|delete|drop|from|where|values|table|union)\b|\[sql:|\[parameters:"
    r"|psycopg|sqlalchemy|sqlite3|asyncpg",
    re.IGNORECASE,
)
_TRACEBACK_LEAK_RE = re.compile(r"Traceback|File \"|\bline \d+|\bat [\w.$]+\(")
_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


@dataclass(frozen=True)
class Case:
    kind: str  # "api" | "http" | "unhandled"
    status: int
    code: str | None
    exc_type: type[Exception]
    phrase: str
    message: str
    secrets: tuple[str, ...]
    paths: tuple[str, ...]
    sql: tuple[str, ...]
    unsafe: bool  # message contains a traceback or SQL fragment


# ------------------------------------------------------------- strategies

_seg = st.text(alphabet=string.ascii_lowercase + string.digits + "_-", min_size=1, max_size=10)
_ext = st.sampled_from(EXTS)

posix_abs = st.builds(
    lambda prefix, segs, ext: prefix + "/" + "/".join(segs) + (f".{ext}" if ext else ""),
    st.sampled_from(("", "~", ".", "..")),
    st.lists(_seg, min_size=1, max_size=4),
    st.none() | _ext,
)
windows_drive = st.builds(
    lambda drive, segs, ext: f"{drive}:\\" + "\\".join(segs) + f".{ext}",
    st.sampled_from("CDE"),
    st.lists(_seg, min_size=1, max_size=4),
    _ext,
)
windows_unc = st.builds(lambda host, share, name, ext: f"\\\\{host}\\{share}\\{name}.{ext}", _seg, _seg, _seg, _ext)
relative = st.one_of(
    st.lists(_seg, min_size=3, max_size=5).map("/".join),
    st.builds(lambda d, n, e: f"{d}/{n}.{e}", _seg, _seg, _ext),
)
paths = st.one_of(posix_abs, windows_drive, windows_unc, relative)

_case = st.sampled_from((str.upper, str.lower))
sql_fragments = st.builds(
    lambda template, table, column, n, case: case(template.format(t=table, c=column, n=n)),
    st.sampled_from(
        (
            "SELECT {c} FROM {t} WHERE id = {n}",
            "INSERT INTO {t} ({c}) VALUES (%(p)s)",
            "UPDATE {t} SET {c} = 'x'",
            "DELETE FROM {t} WHERE {c} = {n}",
            "DROP TABLE {t}",
            "[SQL: SELECT {c} FROM {t}]",
            "(psycopg2.errors.UniqueViolation) duplicate key value violates {t}_{c}_key",
            "sqlalchemy.exc.OperationalError: no such column {t}.{c}",
            "(sqlite3.IntegrityError) UNIQUE constraint failed: {t}.{c}",
        )
    ),
    st.sampled_from(TABLES),
    st.sampled_from(COLUMNS),
    st.integers(min_value=0, max_value=10_000),
    _case,
)


def _python_traceback(path: str, line: int, func: str, exc: str) -> str:
    return (
        "Traceback (most recent call last):\n"
        f'  File "{path}", line {line}, in {func}\n'
        f'    raise {exc}("boom")\n'
        f"{exc}: boom"
    )


tracebacks = st.one_of(
    st.builds(
        _python_traceback,
        paths,
        st.integers(min_value=1, max_value=9999),
        st.sampled_from(FUNCS),
        st.sampled_from([t.__name__ for t in UNHANDLED_TYPES]),
    ),
    st.builds(
        lambda p, n, f: f'File "{p}", line {n}, in {f}',
        paths,
        st.integers(min_value=1, max_value=9999),
        st.sampled_from(FUNCS),
    ),
    st.builds(
        lambda f, n: f"\n\tat com.ddi.api.Handler.{f}(Handler.java:{n})",
        st.sampled_from(FUNCS),
        st.integers(min_value=1, max_value=9999),
    ),
)

# High-entropy configured secrets: at least one letter and one digit, 12+ chars,
# so they cannot collide with the fixed vocabulary (codes, default messages).
secret_values = st.text(alphabet=string.ascii_lowercase + string.digits, min_size=12, max_size=40).filter(
    lambda s: any(c.isdigit() for c in s) and any(c.isalpha() for c in s)
)
phrases = st.lists(st.sampled_from(WORDS), min_size=1, max_size=4).map(" ".join)


@st.composite
def cases(draw: Any) -> Case:
    secrets = tuple(draw(st.lists(secret_values, min_size=1, max_size=3, unique=True)))
    phrase = draw(phrases)
    parts: list[str] = [phrase]
    used_paths: list[str] = []
    used_sql: list[str] = []
    unsafe = False
    for _ in range(draw(st.integers(min_value=1, max_value=6))):
        kind = draw(st.sampled_from(("word", "path", "secret", "sql", "traceback")))
        if kind == "word":
            fragment = draw(phrases)
        elif kind == "path":
            path = draw(paths)
            used_paths.append(path)
            left, right = draw(st.sampled_from(WRAPPERS))
            fragment = f"{left}{path}{right}"
        elif kind == "secret":
            secret = draw(st.sampled_from(secrets))
            shape = draw(st.sampled_from(("{s}", "token={s}", "key {s}", "'{s}'", "x{s}y")))
            fragment = shape.format(s=secret)
        elif kind == "sql":
            fragment = draw(sql_fragments)
            used_sql.append(fragment)
            unsafe = True
        else:
            fragment = draw(tracebacks)
            unsafe = True
        parts.append(draw(st.sampled_from(SEPARATORS)))
        parts.append(fragment)

    exc_kind = draw(st.sampled_from(("api", "http", "unhandled")))
    return Case(
        kind=exc_kind,
        status=draw(st.sampled_from(STATUSES)),
        code=draw(st.none() | st.sampled_from(sorted(set(DEFAULT_CODES.values())))),
        exc_type=draw(st.sampled_from(UNHANDLED_TYPES)),
        phrase=phrase,
        message="".join(parts),
        secrets=secrets,
        paths=tuple(used_paths),
        sql=tuple(used_sql),
        unsafe=unsafe,
    )


# -------------------------------------------------------------------- app

_current: dict[str, Any] = {"exc": None, "secrets": ()}

app = FastAPI()
install_error_handlers(app, secret_values=lambda: _current["secrets"])


@app.get("/raise")
def _raise() -> None:
    raise _current["exc"]


client = TestClient(app, raise_server_exceptions=False)


def _build_exception(case: Case) -> Exception:
    if case.kind == "api":
        return ApiError(case.status, case.code, case.message)
    if case.kind == "http":
        return HTTPException(case.status, case.message)
    return case.exc_type(case.message)


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


# Feature: paid-access-security-and-assistant, Property 64: Sanitised error responses
@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(case=cases())
def test_error_responses_are_sanitised(case: Case) -> None:
    """For any exception raised in a handler, including messages containing paths,
    SQL or configured secret values, the error response body contains no
    traceback, file system path, SQL text or configured secret value.

    **Validates: Requirements 19.7**
    """
    _current["exc"] = _build_exception(case)
    _current["secrets"] = case.secrets

    response = client.get("/raise")
    body = response.json()

    expected_status = 500 if case.kind == "unhandled" else case.status
    assert response.status_code == expected_status
    assert isinstance(body, dict) and set(body) <= ENVELOPE_KEYS
    assert isinstance(body["error"], str) and _CODE_RE.match(body["error"])
    assert isinstance(body["message"], str) and body["message"].strip()

    for secret in case.secrets:
        assert secret not in response.text

    for text in _strings(body):
        assert "/" not in text and "\\" not in text, text
        for path in case.paths:
            assert path not in text
        for sql in case.sql:
            assert sql not in text
        assert not _SQL_LEAK_RE.search(text), text
        assert not _TRACEBACK_LEAK_RE.search(text), text
        for secret in case.secrets:
            assert secret not in text

    # The envelope still says something useful, so a blanket generic reply
    # cannot pass for sanitising.
    if case.kind == "unhandled":
        assert body == {"error": "internal_error", "message": DEFAULT_MESSAGES[500]}
    else:
        expected_code = case.code if case.kind == "api" and case.code else default_code(case.status)
        assert body["error"] == expected_code
        if not case.unsafe:
            assert body["message"].startswith(case.phrase)
