"""API error envelope and the single exception handler (Req 15.5, 19.4, 19.7).

Every error response body is::

    {"error": "<code>", "message": "<human text>",
     "fields": [{"name": ..., "rule": ...}]?, "plan": "<id>"?, "retry_after_s": n?}

* Schema failures (:class:`fastapi.exceptions.RequestValidationError`, and
  :class:`InputValidationError` raised by route code such as the sort
  allowlist) return 422 ``invalid_input`` naming each failing field and the
  rule it broke. Submitted values are never echoed back.
* :class:`ApiError` lets route code choose the status, code, message, ``plan``
  (402) and ``retry_after_s`` (429, also sent as ``Retry-After``).
* ``HTTPException`` (FastAPI / Starlette, including router 404/405 and the
  body-size 413) keeps its status and headers; its detail becomes the message.
* Any other exception is a 500 ``internal_error`` with a fixed message. The
  exception goes to the log only (``exc_info``); the redacting log filter is
  installed at startup (task 7.17).

Every message passes through :func:`sanitise_message`: text that looks like a
traceback or SQL is replaced by the status's generic message, file system
paths become ``[path]``, configured secret values become ``[REDACTED]`` and the
result goes through :func:`ddi_ai.security.redactor.redact_text`. The finished
envelope then goes through :func:`ddi_ai.security.redactor.redact`.

Wiring into the app is task 7.17: call :func:`install_error_handlers` once on
the FastAPI app. It also forces ``app.debug = False`` because Starlette's debug
mode renders tracebacks in 500 responses.
"""

from __future__ import annotations

import http
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ddi_ai.security.redactor import REDACTED, redact, redact_text

logger = logging.getLogger(__name__)

PATH_PLACEHOLDER = "[path]"
MAX_MESSAGE_CHARS = 500
MAX_FIELDS = 50
MAX_FIELD_NAME_CHARS = 200
MIN_SECRET_CHARS = 8  # shorter configured values are too likely to collide with ordinary text

INVALID_INPUT = "invalid_input"
INTERNAL_ERROR = "internal_error"

# Design "Error Handling" table plus the generic HTTP cases.
DEFAULT_CODES: Mapping[int, str] = {
    400: "bad_request",
    401: "authentication_required",
    402: "payment_required",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    406: "not_acceptable",
    409: "conflict",
    410: "gone",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: INVALID_INPUT,
    429: "too_many_requests",
    500: INTERNAL_ERROR,
    502: "bad_gateway",
    503: "service_unavailable",
    504: "gateway_timeout",
}
DEFAULT_MESSAGES: Mapping[int, str] = {
    400: "The request could not be processed.",
    401: "Authentication is required.",
    402: "A plan is required to access this content.",
    403: "You do not have permission to do this.",
    404: "Not found.",
    405: "Method not allowed.",
    409: "The request conflicts with the current state.",
    413: "The request body is too large.",
    415: "Unsupported media type.",
    422: "The request failed validation.",
    429: "Too many requests. Try again later.",
    500: "An unexpected error occurred.",
    502: "An upstream service failed.",
    503: "The service is temporarily unavailable.",
    504: "An upstream service timed out.",
}

_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_RULE_UNSAFE_RE = re.compile(r"[^a-z0-9_]")
_PLAN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
_SOURCES = frozenset({"body", "query", "path", "header", "cookie"})
_NO_BODY_STATUSES = frozenset({204, 304})

# ------------------------------------------------------------- sanitising

_TRACEBACK_RE = re.compile(
    r"Traceback \(most recent call last\)"
    r"|\bFile \"[^\"\n]+\", line \d+"
    r"|^\s+at [\w.$]+\(",  # JVM / JS style frames
    re.MULTILINE,
)
_SQL_RE = re.compile(
    r"\bSELECT\b[\s\S]{0,400}?\bFROM\b"
    r"|\bINSERT\s+INTO\b"
    r"|\bUPDATE\s+[\w.\"`\[\]]+\s+SET\b"
    r"|\bDELETE\s+FROM\b"
    r"|\b(?:CREATE|DROP|ALTER|TRUNCATE)\s+(?:TABLE|INDEX|VIEW|SCHEMA|DATABASE|SEQUENCE|TRIGGER|FUNCTION)\b"
    r"|\bUNION\s+(?:ALL\s+)?SELECT\b"
    r"|\[SQL:|\[parameters:|\bsqlalchemy\b|\bpsycopg2?\b|\bsqlite3\b|\basyncpg\b",
    re.IGNORECASE,
)
# Windows drive paths, UNC paths and any token containing a backslash.
_BACKSLASH_PATH_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s\"'<>|,;]*|[^\s\"'<>|,;]*\\[^\s\"'<>|,;]*")
# Absolute / home / relative-dot POSIX paths. Not preceded by a word char, ``/``
# or ``:`` so URLs (``https://host/x``), ratios (``1/2``) and ``and/or`` survive.
_POSIX_ABS_RE = re.compile(r"(?<![\w/:.~\-])(?:~|\.{1,2})?/[^\s/\"'<>|,;:]+(?:/[^\s/\"'<>|,;:]*)*")
# Relative paths: two or more separators, or a final segment with an extension
# (``storage/private/a.wav``, ``app/main.py``). ``text/plain`` and ``and/or`` survive.
_POSIX_REL_RE = re.compile(
    r"(?<![\w/:.\-])[\w.\-]+(?:/[\w.\-]+){2,}/?"
    r"|(?<![\w/:.\-])[\w.\-]+/[\w\-]+\.[A-Za-z0-9]{1,8}\b"
)


def scrub_paths(text: str) -> str:
    """Replace file system paths in ``text`` with :data:`PATH_PLACEHOLDER`."""
    text = _BACKSLASH_PATH_RE.sub(PATH_PLACEHOLDER, text)
    text = _POSIX_ABS_RE.sub(PATH_PLACEHOLDER, text)
    return _POSIX_REL_RE.sub(PATH_PLACEHOLDER, text)


def looks_unsafe(text: str) -> bool:
    """True when ``text`` contains a traceback or SQL and must not be shown at all."""
    return bool(_TRACEBACK_RE.search(text) or _SQL_RE.search(text))


def _scrub_secrets(text: str, secrets: Iterable[str]) -> str:
    for value in sorted({s for s in secrets if s and len(s) >= MIN_SECRET_CHARS}, key=len, reverse=True):
        text = text.replace(value, REDACTED)
    return text


def default_message(status_code: int) -> str:
    if status_code in DEFAULT_MESSAGES:
        return DEFAULT_MESSAGES[status_code]
    return DEFAULT_MESSAGES[500] if status_code >= 500 else DEFAULT_MESSAGES[400]


def default_code(status_code: int) -> str:
    if status_code in DEFAULT_CODES:
        return DEFAULT_CODES[status_code]
    return INTERNAL_ERROR if status_code >= 500 else "bad_request"


def sanitise_message(message: Any, status_code: int, secrets: Iterable[str] = ()) -> str:
    """Safe human text for an error response.

    Tracebacks and SQL replace the whole message with the status's generic
    text; paths, configured secrets and redactor patterns are masked; the
    result is capped at :data:`MAX_MESSAGE_CHARS`.
    """
    if not isinstance(message, str) or not message.strip():
        return default_message(status_code)
    if looks_unsafe(message):
        return default_message(status_code)
    text = _scrub_secrets(message, secrets)
    text = scrub_paths(text)
    text = redact_text(text)
    text = " ".join(text.split())  # single line: no multi-line dumps
    if len(text) > MAX_MESSAGE_CHARS:
        text = text[: MAX_MESSAGE_CHARS - 1].rstrip() + "…"
    return text or default_message(status_code)


# ------------------------------------------------------------- exceptions


@dataclass(frozen=True)
class FieldError:
    """One failing field: dotted ``name`` and the broken ``rule`` (e.g. ``string_too_long``)."""

    name: str
    rule: str

    def as_dict(self) -> dict[str, str]:
        return {"name": self.name, "rule": self.rule}


class ApiError(Exception):
    """An error response chosen by route code. ``str(exc)`` is the code only."""

    def __init__(
        self,
        status_code: int,
        error: str | None = None,
        message: str | None = None,
        *,
        fields: Sequence[FieldError] | None = None,
        plan: str | None = None,
        retry_after_s: int | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.error = error or default_code(status_code)
        self.message = message
        self.fields = tuple(fields or ())
        self.plan = plan
        self.retry_after_s = retry_after_s
        self.headers = dict(headers or {})
        super().__init__(self.error)


class InputValidationError(ApiError):
    """422 ``invalid_input`` raised by route code (allowlists, cross-field checks)."""

    def __init__(self, fields: Sequence[FieldError], message: str | None = None) -> None:
        super().__init__(422, INVALID_INPUT, message, fields=fields)


# --------------------------------------------------------------- envelope


def _safe_code(error: Any, status_code: int) -> str:
    return error if isinstance(error, str) and _CODE_RE.match(error) else default_code(status_code)


def _safe_field(field: FieldError) -> dict[str, str]:
    name = redact_text(scrub_paths(str(field.name)))[:MAX_FIELD_NAME_CHARS] or "request"
    rule = _RULE_UNSAFE_RE.sub("_", str(field.rule).lower())[:64] or "invalid"
    return {"name": name, "rule": rule}


def error_body(
    status_code: int,
    error: str | None = None,
    message: Any = None,
    *,
    fields: Iterable[FieldError] | None = None,
    plan: str | None = None,
    retry_after_s: int | float | None = None,
    secrets: Iterable[str] = (),
) -> dict[str, Any]:
    """The sanitised, redacted envelope for one error response."""
    secrets = tuple(secrets)
    body: dict[str, Any] = {
        "error": _safe_code(error, status_code),
        "message": sanitise_message(message, status_code, secrets),
    }
    if fields is not None:
        seen: list[dict[str, str]] = []
        for field in fields:
            entry = _safe_field(field)
            if entry not in seen:
                seen.append(entry)
            if len(seen) >= MAX_FIELDS:
                break
        body["fields"] = seen
    if plan is not None and isinstance(plan, str) and _PLAN_RE.match(plan):
        body["plan"] = plan
    if retry_after_s is not None and not isinstance(retry_after_s, bool):
        try:
            seconds = max(0, int(-(-float(retry_after_s) // 1)))  # ceil, never negative
        except (TypeError, ValueError, OverflowError):
            seconds = None
        if seconds is not None:
            body["retry_after_s"] = seconds
    return redact(body)


def error_response(
    status_code: int,
    error: str | None = None,
    message: Any = None,
    *,
    fields: Iterable[FieldError] | None = None,
    plan: str | None = None,
    retry_after_s: int | float | None = None,
    headers: Mapping[str, str] | None = None,
    secrets: Iterable[str] = (),
) -> Response:
    """JSON error response; ``Retry-After`` is set whenever ``retry_after_s`` is present."""
    out_headers = {k: v for k, v in (headers or {}).items() if k.lower() not in ("content-length", "content-type")}
    if status_code in _NO_BODY_STATUSES:
        return Response(status_code=status_code, headers=out_headers)
    body = error_body(
        status_code, error, message, fields=fields, plan=plan, retry_after_s=retry_after_s, secrets=secrets
    )
    if "retry_after_s" in body:
        out_headers = {k: v for k, v in out_headers.items() if k.lower() != "retry-after"}
        out_headers["Retry-After"] = str(body["retry_after_s"])
    return JSONResponse(body, status_code=status_code, headers=out_headers)


def fields_from_validation_errors(errors: Iterable[Mapping[str, Any]]) -> list[FieldError]:
    """Pydantic/FastAPI error dicts -> field names and rules. Input values are dropped."""
    out: list[FieldError] = []
    for err in errors:
        loc = [str(part) for part in (err.get("loc") or ())]
        if len(loc) > 1 and loc[0] in _SOURCES:
            loc = loc[1:]
        name = ".".join(loc) or "request"
        out.append(FieldError(name=name, rule=str(err.get("type") or "invalid")))
    return out


def _retry_after_from_headers(headers: Mapping[str, str] | None) -> int | None:
    for key, value in (headers or {}).items():
        if key.lower() == "retry-after" and str(value).strip().isdigit():
            return int(str(value).strip())
    return None


# ---------------------------------------------------------------- handlers


class ErrorHandlers:
    """The exception handlers registered by :func:`install_error_handlers`.

    Args:
        secret_values: configured secret values (or a callable returning them,
            read per error) that must never appear in a response.
    """

    def __init__(self, secret_values: Iterable[str] | Callable[[], Iterable[str]] = ()) -> None:
        if callable(secret_values):
            self._secrets_source: Callable[[], Iterable[str]] = secret_values
        else:
            frozen = tuple(secret_values)
            self._secrets_source = lambda: frozen

    def _secrets(self) -> tuple[str, ...]:
        try:
            return tuple(str(s) for s in self._secrets_source() if s)
        except Exception:  # noqa: BLE001 - a broken source must not break error handling
            logger.warning("secret value source failed while rendering an error response")
            return ()

    async def api_error(self, request: Request, exc: Exception) -> Response:
        assert isinstance(exc, ApiError)
        return error_response(
            exc.status_code,
            exc.error,
            exc.message,
            fields=exc.fields if exc.fields else None,
            plan=exc.plan,
            retry_after_s=exc.retry_after_s,
            headers=exc.headers,
            secrets=self._secrets(),
        )

    async def request_validation(self, request: Request, exc: Exception) -> Response:
        assert isinstance(exc, RequestValidationError)
        return error_response(
            422,
            INVALID_INPUT,
            DEFAULT_MESSAGES[422],
            fields=fields_from_validation_errors(exc.errors()),
            secrets=self._secrets(),
        )

    async def http_exception(self, request: Request, exc: Exception) -> Response:
        assert isinstance(exc, StarletteHTTPException)
        status_code = exc.status_code
        detail = exc.detail
        phrase = _status_phrase(status_code)
        message = None if not isinstance(detail, str) or detail == phrase else detail
        return error_response(
            status_code,
            default_code(status_code),
            message,
            retry_after_s=_retry_after_from_headers(exc.headers),
            headers=exc.headers,
            secrets=self._secrets(),
        )

    async def unhandled(self, request: Request, exc: Exception) -> Response:
        logger.error(
            "unhandled %s on %s %s", type(exc).__name__, request.method, request.url.path, exc_info=exc
        )
        return error_response(500, INTERNAL_ERROR, DEFAULT_MESSAGES[500])


def _status_phrase(status_code: int) -> str | None:
    try:
        return http.HTTPStatus(status_code).phrase
    except ValueError:
        return None


def secret_values_from_config(config: Any) -> list[str]:
    """Configured secret values (``required_secrets``) to scrub from responses."""
    from ddi_ai.security.secrets_check import required_secrets

    values: list[str] = []
    try:
        specs = required_secrets(config)
    except Exception:  # noqa: BLE001 - partial configs (tests) have no secrets section
        return values
    for spec in specs:
        try:
            value = spec.read(config)
        except Exception:  # noqa: BLE001
            continue
        if value and len(value) >= MIN_SECRET_CHARS and value not in values:
            values.append(value)
    return values


def install_error_handlers(
    app: FastAPI, *, secret_values: Iterable[str] | Callable[[], Iterable[str]] = ()
) -> ErrorHandlers:
    """Register the single error envelope on ``app`` (call before the app starts).

    Replaces FastAPI's default handlers for ``HTTPException`` and
    ``RequestValidationError``, adds :class:`ApiError` and a catch-all for any
    other exception, and turns Starlette debug mode off.
    """
    handlers = ErrorHandlers(secret_values)
    app.debug = False  # debug mode renders tracebacks in 500 responses (Req 19.7)
    app.add_exception_handler(ApiError, handlers.api_error)
    app.add_exception_handler(RequestValidationError, handlers.request_validation)
    app.add_exception_handler(StarletteHTTPException, handlers.http_exception)
    app.add_exception_handler(Exception, handlers.unhandled)
    return handlers


__all__ = [
    "ApiError",
    "DEFAULT_CODES",
    "DEFAULT_MESSAGES",
    "ErrorHandlers",
    "FieldError",
    "INTERNAL_ERROR",
    "INVALID_INPUT",
    "InputValidationError",
    "PATH_PLACEHOLDER",
    "default_code",
    "default_message",
    "error_body",
    "error_response",
    "fields_from_validation_errors",
    "install_error_handlers",
    "looks_unsafe",
    "sanitise_message",
    "scrub_paths",
    "secret_values_from_config",
]
