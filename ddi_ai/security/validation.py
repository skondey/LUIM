"""Strict request validation (Req 15.5, 19.4, 19.5).

* :class:`StrictModel` - base for every request model. Unknown fields are
  rejected (``extra="forbid"``), so a PII field the PII_Inventory does not list
  for a feature fails as invalid input and nothing is stored (Req 15.5).
* Bounded field helpers - :func:`bounded_str`, :func:`bounded_int`,
  :func:`bounded_float` and :func:`bounded_list` build ``Annotated`` types with
  a maximum length, a minimum *and* maximum, or a maximum item count (Req 19.4).
  They carry ``annotated_types`` / pydantic constraints, not ``Field``, so the
  same type works in a model, a path parameter and a query parameter, and the
  bounds appear in the OpenAPI schema (``maxLength``, ``minimum``/``maximum``,
  ``maxItems``). A list *query* parameter still needs ``Query()``::

      class CourseCreate(StrictModel):
          title: bounded_str(200, min_length=1)
          tags: bounded_list(bounded_str(40), max_items=20) = []

      def list_courses(limit: bounded_int(ge=1, le=100) = 20): ...

* :class:`BodySizeLimitMiddleware` - pure ASGI middleware rejecting non-upload
  request bodies above the limit (default 1 MB, ``security.max_body_mb``)
  with 413 ``payload_too_large``. Upload routes (:data:`DEFAULT_UPLOAD_ROUTES`)
  are exempt; they enforce their own per-type limits (``security/uploads.py``),
  with an optional outer cap (``security.voice_upload_max_mb``).
* Sort allowlists (Req 19.5) - user-selectable sort columns come only from a
  fixed ``SORT_ALLOWLIST`` mapping built with :func:`make_sort_allowlist`;
  :func:`resolve_sort` maps ``"-created_at"`` to a column and direction and
  rejects anything else with 422 before any SQL is built.

Wiring the middleware into the app is task 7.17.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, MutableMapping
from dataclasses import dataclass
from re import Pattern
from types import MappingProxyType
from typing import Annotated, Any

from annotated_types import Ge, Le, Len
from pydantic import AllowInfNan, BaseModel, ConfigDict, StringConstraints
from starlette.exceptions import HTTPException

from ddi_ai.security.errors import FieldError, InputValidationError, error_body

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

MB = 1024 * 1024
DEFAULT_MAX_BODY_BYTES = 1 * MB

# ----------------------------------------------------------- strict models


class StrictModel(BaseModel):
    """Request model base: unknown fields are a 422 ``extra_forbidden`` error."""

    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------ field helpers


def _check_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    return value


def bounded_str(max_length: int, *, min_length: int = 0, pattern: str | None = None) -> Any:
    """``str`` with ``min_length <= len <= max_length`` (and an optional regex)."""
    _check_int("max_length", max_length)
    _check_int("min_length", min_length)
    if min_length < 0 or max_length < 1 or min_length > max_length:
        raise ValueError(f"invalid string bounds: min_length={min_length}, max_length={max_length}")
    if pattern is not None:
        re.compile(pattern)  # fail at definition time, not per request
    return Annotated[str, StringConstraints(min_length=min_length, max_length=max_length, pattern=pattern)]


def bounded_int(*, ge: int, le: int) -> Any:
    """``int`` with ``ge <= value <= le``; both bounds are required."""
    _check_int("ge", ge)
    _check_int("le", le)
    if ge > le:
        raise ValueError(f"invalid int bounds: ge={ge}, le={le}")
    return Annotated[int, Ge(ge), Le(le)]


def bounded_float(*, ge: float, le: float) -> Any:
    """Finite ``float`` with ``ge <= value <= le``; both bounds are required, NaN/inf rejected."""
    for name, value in (("ge", ge), ("le", le)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{name} must be a finite number")
    if ge > le:
        raise ValueError(f"invalid float bounds: ge={ge}, le={le}")
    return Annotated[float, Ge(ge), Le(le), AllowInfNan(False)]


def bounded_list(item_type: Any, *, max_items: int, min_items: int = 0) -> Any:
    """``list[item_type]`` with ``min_items <= len <= max_items``. Bound the item type too."""
    _check_int("max_items", max_items)
    _check_int("min_items", min_items)
    if min_items < 0 or max_items < 1 or min_items > max_items:
        raise ValueError(f"invalid list bounds: min_items={min_items}, max_items={max_items}")
    return Annotated[list[item_type], Len(min_items, max_items)]  # type: ignore[valid-type]


# Common shapes. Prefer an explicit bound when a field has a known natural size.
ShortStr = bounded_str(255)
LongText = bounded_str(10_000)
Identifier = bounded_str(64, min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")
PageLimit = bounded_int(ge=1, le=100)
PageOffset = bounded_int(ge=0, le=1_000_000)

# ------------------------------------------------------------ sort allowlist

SORT_KEY_PATTERN = r"^[+-]?[a-z][a-z0-9_]{0,63}$"
SortParam = bounded_str(65, min_length=1, pattern=SORT_KEY_PATTERN)
SortAllowlist = Mapping[str, Any]
_SORT_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def make_sort_allowlist(columns: Mapping[str, Any]) -> SortAllowlist:
    """Read-only ``SORT_ALLOWLIST``: public sort key -> column (e.g. ``Course.created_at``).

    Keys must be lower-case identifiers; values must provide ``asc()`` and ``desc()``.
    """
    if not columns:
        raise ValueError("a sort allowlist needs at least one column")
    for key, column in columns.items():
        if not isinstance(key, str) or not _SORT_KEY_RE.match(key):
            raise ValueError(f"invalid sort key {key!r}")
        if not (callable(getattr(column, "asc", None)) and callable(getattr(column, "desc", None))):
            raise TypeError(f"sort column for {key!r} must provide asc() and desc()")
    return MappingProxyType(dict(columns))


@dataclass(frozen=True)
class SortSpec:
    key: str
    column: Any
    descending: bool

    def order_by(self) -> Any:
        """The ordering clause (``column.desc()`` / ``column.asc()``) for ``.order_by()``."""
        return self.column.desc() if self.descending else self.column.asc()


def resolve_sort(
    allowlist: SortAllowlist, value: str | None, *, default: str, field: str = "sort"
) -> SortSpec:
    """Map a client sort value (``key``, ``+key`` or ``-key``) to an allowlisted column.

    ``None`` or ``""`` uses ``default`` (same syntax). Anything not in the
    allowlist raises :class:`InputValidationError` (422, rule ``allowlist``);
    the value is never placed in SQL text.
    """
    use_default = value is None or value == ""
    raw = default if use_default else value
    if isinstance(raw, str):
        descending = raw.startswith("-")
        key = raw[1:] if raw[:1] in ("+", "-") else raw
        if key in allowlist and _SORT_KEY_RE.match(key):
            return SortSpec(key=key, column=allowlist[key], descending=descending)
    if use_default:
        raise ValueError(f"default sort {default!r} is not in the allowlist")
    raise InputValidationError([FieldError(name=field, rule="allowlist")])


# --------------------------------------------------------- body-size limit

# Multipart upload endpoints; each enforces its own size limit while reading.
DEFAULT_UPLOAD_ROUTES: tuple[str, ...] = (
    r"/api/voice/enroll/upload",
    r"/api/voice/enroll/microphone",
    r"/api/voice/profiles/[^/]+/verification",
)


def _format_mb(limit_bytes: int) -> str:
    if limit_bytes >= MB:
        return f"{limit_bytes / MB:g} MB"
    if limit_bytes >= 1024:
        return f"{limit_bytes / 1024:g} KB"
    return f"{limit_bytes} bytes"


class RequestBodyTooLarge(HTTPException):
    """413 raised from the wrapped ``receive`` when the streamed body passes the limit.

    It subclasses ``HTTPException`` so FastAPI's body parsing re-raises it
    unchanged and the error handler renders the standard envelope.
    """

    def __init__(self, limit_bytes: int) -> None:
        self.limit_bytes = limit_bytes
        super().__init__(413, f"The request body exceeds the {_format_mb(limit_bytes)} limit.")


def _declared_length(scope: Scope) -> int | None:
    longest: int | None = None
    for name, value in scope.get("headers") or ():
        if bytes(name).lower() != b"content-length":
            continue
        text = bytes(value).decode("latin-1").strip()
        if not text.isdigit():
            continue  # malformed: the server rejects it; the streamed count still applies
        length = int(text)
        longest = length if longest is None else max(longest, length)
    return longest


class BodySizeLimitMiddleware:
    """Reject request bodies larger than ``max_bytes`` with 413 ``payload_too_large``.

    Args:
        app: the wrapped ASGI app.
        max_bytes: limit for non-upload routes (default 1 MB).
        exempt_paths: regexes matched in full against the request path; these
            upload routes skip ``max_bytes``.
        upload_max_bytes: optional outer cap for exempt routes (``None``: none).

    A declared ``Content-Length`` above the limit is rejected before the app
    runs. Bodies without one (chunked) are counted as they stream; the first
    chunk that crosses the limit raises :class:`RequestBodyTooLarge`.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_bytes: int = DEFAULT_MAX_BODY_BYTES,
        exempt_paths: Iterable[str | Pattern[str]] = DEFAULT_UPLOAD_ROUTES,
        upload_max_bytes: int | None = None,
    ) -> None:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
            raise ValueError("max_bytes must be a positive int")
        if upload_max_bytes is not None and (
            isinstance(upload_max_bytes, bool) or not isinstance(upload_max_bytes, int) or upload_max_bytes < 1
        ):
            raise ValueError("upload_max_bytes must be a positive int or None")
        self.app = app
        self.max_bytes = max_bytes
        self.upload_max_bytes = upload_max_bytes
        self.exempt = tuple(p if isinstance(p, re.Pattern) else re.compile(p) for p in exempt_paths)

    def limit_for(self, path: str) -> int | None:
        """Byte limit for ``path``; ``None`` means unlimited here."""
        if any(pattern.fullmatch(path) for pattern in self.exempt):
            return self.upload_max_bytes
        return self.max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope.get("path") or "")
        if limit is None:
            await self.app(scope, receive, send)
            return
        declared = _declared_length(scope)
        if declared is not None and declared > limit:
            await _send_too_large(send, limit)
            return

        received = 0
        started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body") or b"")
                if received > limit:
                    raise RequestBodyTooLarge(limit)
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except RequestBodyTooLarge:
            if started:
                raise
            await _send_too_large(send, limit)


async def _send_too_large(send: Send, limit: int) -> None:
    body = json.dumps(
        error_body(413, "payload_too_large", f"The request body exceeds the {_format_mb(limit)} limit.")
    ).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("latin-1")),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def body_limits_from_config(config: Any) -> dict[str, Any]:
    """``BodySizeLimitMiddleware`` kwargs from ``security.max_body_mb`` / ``voice_upload_max_mb``."""
    security = getattr(config, "security", None)
    max_mb = getattr(security, "max_body_mb", None) or DEFAULT_MAX_BODY_BYTES / MB
    upload_mb = getattr(security, "voice_upload_max_mb", None)
    return {
        "max_bytes": max(1, int(float(max_mb) * MB)),
        "upload_max_bytes": max(1, int(float(upload_mb) * MB)) if upload_mb else None,
    }


__all__ = [
    "BodySizeLimitMiddleware",
    "DEFAULT_MAX_BODY_BYTES",
    "DEFAULT_UPLOAD_ROUTES",
    "Identifier",
    "LongText",
    "PageLimit",
    "PageOffset",
    "RequestBodyTooLarge",
    "SORT_KEY_PATTERN",
    "ShortStr",
    "SortAllowlist",
    "SortParam",
    "SortSpec",
    "StrictModel",
    "body_limits_from_config",
    "bounded_float",
    "bounded_int",
    "bounded_list",
    "bounded_str",
    "make_sort_allowlist",
    "resolve_sort",
]
