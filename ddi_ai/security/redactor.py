"""Log_Redactor (Req 6.2, 15.7, 20.3, 20.6, 20.9, 27.5).

Removes or masks PII and secrets before a log record, error report or
Assistant log record is written.

* :func:`redact_text` - pure, over free text.
* :func:`redact` - pure, over structured values (mappings, sequences, scalars).
  Values under a sensitive key (:func:`is_sensitive_key`) are replaced whole.
* :class:`RedactingFilter` - stdlib :class:`logging.Filter` that redacts the
  formatted message, exception text, stack info and ``extra`` fields in place.
  If redaction raises, the record is replaced by one that carries only the
  level, UTC timestamp, component (logger name) and ``"redaction failed"``
  (Req 20.9). :func:`install_redacting_filter` puts it on the root, Celery,
  uvicorn and gunicorn loggers and their handlers (API startup and the Celery
  logging signals).

What is masked (Req 20.3, 15.7, 27.5):

* email addresses -> first local character + ``***`` + ``@`` + full domain
* values of passwords, access/refresh/verification tokens (``token=`` query
  values included, Req 6.2), MFA and recovery codes, cookies, authorization
  headers, API keys and webhook/other secrets, in ``key=value`` /
  ``key: value`` / JSON / repr text and in structured fields
* Display_Name and Milestone_Text values (keys such as ``display_name``,
  ``displayName``, ``milestone_text``); an unquoted free-text value runs to the
  end of its line, as header values do, because names contain spaces
* bearer tokens, JWTs, credentials in URLs and well-known API key shapes
* card-like numbers: 13-19 digits, optionally separated by spaces or hyphens
* phone numbers: 7-15 digits ignoring spaces, hyphens, dots, parentheses and a
  leading ``+``; standalone digit runs of 7+ digits are treated the same way
* IPv4 and IPv6 addresses

Everything except emails becomes :data:`REDACTED`. UUIDs, ISO-8601 dates and
timestamps, long hex digests and plain decimals (``0.001234``) are kept so
logs stay usable. Numbers stored as ``int``/``float`` in structured fields are
kept unless they sit under a sensitive key.

:func:`redact_text` runs its passes until the output stops changing, so
``redact(redact(x)) == redact(x)`` (Req 20.6).
"""

from __future__ import annotations

import ipaddress
import logging
import re
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timezone
from typing import Any

REDACTED = "[REDACTED]"
EMAIL_MASK = "***"
REDACTION_FAILED = "redaction failed"

_MAX_PASSES = 4  # fixpoint iterations in redact_text; one or two are typical
_MAX_DEPTH = 32  # nested structures deeper than this are replaced whole

# ------------------------------------------------------------ sensitive keys

# Matched against the key lower-cased with every non-alphanumeric removed.
_KEY_FRAGMENTS: tuple[str, ...] = (
    "password",
    "passwd",
    "passphrase",
    "secret",
    "token",
    "apikey",
    "privatekey",
    "accesskey",
    "signingkey",
    "indexkey",
    "encryptionkey",
    "masterkey",
    "hmackey",
    "authorization",
    "authorisation",
    "cookie",
    "credential",
    "recoverycode",
    "backupcode",
    "mfacode",
    "otpcode",
    "totpcode",
    "verificationcode",
    "sessionid",
    "csrf",
    "bearer",
    # Personal text the dashboard stores (luim design Data Models, Req 24.9): values under
    # keys such as ``display_name`` / ``displayName`` / ``milestone_text_ct`` / ``milestoneText``.
    "displayname",
    "milestonetext",
)
# Short names matched only as whole key segments ("otp" must not hit "footprint").
_KEY_WORDS: frozenset[str] = frozenset({"otp", "totp", "pwd", "jwt", "kek", "dek", "dsn"})
# LLM usage counters such as ``max_tokens`` / ``prompt_tokens`` are not secrets.
_TOKEN_COUNT_RE = re.compile(
    r"(?:max|num|input|output|prompt|completion|total|cached|cache|used|reasoning|context)tokens"
    r"|^tokens(?:used|in|out|count|total|limit|budget)?$"
    r"|token(?:count|usage|limit|budget|i[sz]er|i[sz]ed|i[sz]ation)"
)
# Header-style keys whose unquoted value runs to the end of the line
# (``Authorization: Bearer x``, ``Cookie: a=1; b=2``).
_HEADER_KEYS: frozenset[str] = frozenset({"authorization", "proxyauthorization", "cookie", "setcookie"})
# Free-text personal values may contain spaces (``display_name=Ada Lovelace``), so an unquoted
# value under a key containing one of these fragments also runs to the end of the line
# (luim Property 44, Req 24.9). Display_Name and Milestone_Text never contain line breaks.
_LINE_VALUE_FRAGMENTS: tuple[str, ...] = ("displayname", "milestonetext")
_SEGMENT_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]")


def _compact(key: str) -> str:
    return _NON_ALNUM_RE.sub("", key.lower())


def is_sensitive_key(key: object) -> bool:
    """True when values stored under ``key`` must be replaced with :data:`REDACTED`."""
    if not isinstance(key, str) or not key:
        return False
    compact = _compact(key)
    if not compact:
        return False
    hits = [fragment for fragment in _KEY_FRAGMENTS if fragment in compact]
    if hits:
        return not (hits == ["token"] and _TOKEN_COUNT_RE.search(compact))
    segments = {segment.lower() for segment in _SEGMENT_RE.findall(key)}
    return not segments.isdisjoint(_KEY_WORDS)


def _mask_value(value: Any) -> Any:
    """Replacement for a value under a sensitive key (``None`` / ``""`` carry nothing)."""
    if value is None or value == "":
        return value
    return REDACTED


# ---------------------------------------------------------------- patterns

URL_CREDENTIALS_RE = re.compile(r"(?P<prefix>[A-Za-z][A-Za-z0-9+.\-]*://[^/\s:@]*:)(?P<password>[^/\s@]+)@")
BEARER_RE = re.compile(r"(?i)(?P<scheme>\bbearer\s+)[A-Za-z0-9\-._~+/]+=*")
JWT_RE = re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*")
API_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"sk-(?:ant-|proj-)?[A-Za-z0-9_\-]{16,}"  # OpenAI / Anthropic
    r"|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{8,}"  # Stripe secret / restricted keys
    r"|whsec_[A-Za-z0-9+/=]{8,}"  # Stripe webhook secret
    r"|AKIA[0-9A-Z]{16}"  # AWS access key id
    r"|gh[pousr]_[A-Za-z0-9]{20,}"  # GitHub
    r"|xox[abprs]-[A-Za-z0-9\-]{10,}"  # Slack
    r"|AIza[0-9A-Za-z_\-]{35}"  # Google
    r")"
)
# Free-text ``key=value`` / ``key: value`` / ``"key": "value"``.
_KV_KEY_RE = re.compile(
    r"(?<![\w.\-])(?P<key>[A-Za-z_][\w.\-]{0,99})(?P<sep>[\"']?[ \t]*[:=][ \t]*)",
    re.ASCII,
)
_BARE_VALUE_RE = re.compile(r"[^\s&,;\"'<>)\]}]+")

# RFC 5322 atext plus dots, so every character of the local part is masked.
EMAIL_RE = re.compile(
    r"(?P<local>[A-Za-z0-9!#$%&'*+/=?^_`{|}~.\-]{1,64})"
    r"@(?P<domain>[A-Za-z0-9\-]{1,63}(?:\.[A-Za-z0-9\-]{1,63}){1,8})"
)

# Kept as-is so ids and timestamps survive the digit passes.
_PROTECTED_RE = re.compile(
    r"(?<![0-9A-Za-z])(?:"
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"  # UUID
    r"|[0-9]{4}-[0-9]{2}-[0-9]{2}"  # ISO date, optional time and offset
    r"(?:[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:[.,][0-9]{1,9})?)?(?:Z|[+-][0-9]{2}:?[0-9]{2})?)?"
    r"|(?=[0-9]*[A-Fa-f])[0-9A-Fa-f]{32,}"  # hex digest / opaque id
    r")(?![0-9A-Za-z])"
)
_OCTET = r"(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])"
IPV4_RE = re.compile(rf"(?<![0-9.]){_OCTET}(?:\.{_OCTET}){{3}}(?![0-9])(?!\.[0-9])")
_IPV6_CANDIDATE_RE = re.compile(r"(?<![0-9A-Za-z:])[0-9A-Fa-f:]{2,39}(?![0-9A-Za-z:])")
CARD_RE = re.compile(r"(?<![0-9])[0-9](?:[ \-]?[0-9]){12,18}(?![0-9])")
PHONE_RE = re.compile(r"(?<![\w.+\-])[+(]?[0-9](?:[ .\-()]{0,2}[0-9])*(?!\w)", re.ASCII)
_DECIMAL_RE = re.compile(r"[0-9]+\.[0-9]+")
_MIN_PHONE_DIGITS = 7

# %-style placeholders (``%s``, ``%d``, ``%(name)s``, ``%%``), captured so a split keeps them.
_PLACEHOLDER_SPLIT_RE = re.compile(r"(%(?:\([^)]*\))?[-#0 +]*(?:\d+|\*)?(?:\.(?:\d+|\*))?[diouxXeEfFgGcrsa%])")
# Loggers whose formatter reads ``record.args`` (uvicorn's AccessFormatter unpacks five of them).
ARGS_READ_BY_FORMATTER: frozenset[str] = frozenset({"uvicorn.access"})


# ------------------------------------------------------------- text passes


def mask_email(address: str) -> str:
    """``alice@example.com`` -> ``a***@example.com``; every address in ``address`` is masked."""
    return EMAIL_RE.sub(_mask_email_match, address)


def _mask_email_match(match: re.Match[str]) -> str:
    # Idempotent: a masked local part ``a***`` masks to itself.
    return f"{match.group('local')[0]}{EMAIL_MASK}@{match.group('domain')}"


def _line_end(text: str, start: int) -> int:
    ends = [i for i in (text.find("\n", start), text.find("\r", start)) if i != -1]
    return min(ends) if ends else len(text)


def _closing_quote(text: str, start: int) -> int:
    """Index of the quote closing the one at ``start``, or -1 (line end / text end)."""
    quote = text[start]
    i = start + 1
    while i < len(text):
        char = text[i]
        if char == "\\":
            i += 2
            continue
        if char == quote:
            return i
        if char in "\r\n":
            return -1
        i += 1
    return -1


def _sensitive_value(text: str, start: int, *, header: bool) -> tuple[int, str]:
    """(end index, replacement) for the value of a sensitive key starting at ``start``."""
    if start >= len(text):
        return start, ""
    char = text[start]
    if char in "\"'":
        close = _closing_quote(text, start)
        if close == -1:  # unterminated: mask to the end of the line
            end = _line_end(text, start)
            return end, (char + REDACTED) if end > start + 1 else char
        inner = text[start + 1 : close]
        return close + 1, f"{char}{REDACTED}{char}" if inner else char * 2
    if header:
        value = text[start : _line_end(text, start)].rstrip()
        return (start + len(value), REDACTED) if value else (start, "")
    if text.startswith(REDACTED, start):
        return start + len(REDACTED), REDACTED
    bare = _BARE_VALUE_RE.match(text, start)
    if bare is None:
        return start, ""
    return bare.end(), REDACTED


def _redact_key_values(text: str) -> str:
    out: list[str] = []
    pos = 0
    while True:
        match = _KV_KEY_RE.search(text, pos)
        if match is None:
            break
        key_end = match.end()
        out.append(text[pos:key_end])
        if is_sensitive_key(match.group("key")):
            compact = _compact(match.group("key"))
            header = compact in _HEADER_KEYS or any(fragment in compact for fragment in _LINE_VALUE_FRAGMENTS)
            pos, replacement = _sensitive_value(text, key_end, header=header)
            out.append(replacement)
        else:
            # Resume right after the separator so a value such as a URL is
            # still scanned for nested ``token=`` pairs.
            pos = key_end
    out.append(text[pos:])
    return "".join(out)


def _ipv6_replacement(match: re.Match[str]) -> str:
    candidate = match.group(0)
    if candidate.count(":") < 2 or candidate.strip(":") == "":
        return candidate
    try:
        ipaddress.IPv6Address(candidate)
    except ValueError:
        return candidate
    return REDACTED


def _phone_replacement(match: re.Match[str]) -> str:
    candidate = match.group(0)
    digits = sum(char.isdigit() for char in candidate)
    if digits < _MIN_PHONE_DIGITS or _DECIMAL_RE.fullmatch(candidate):
        return candidate
    return REDACTED


def _redact_numbers(segment: str) -> str:
    if not segment:
        return segment
    segment = IPV4_RE.sub(REDACTED, segment)
    segment = _IPV6_CANDIDATE_RE.sub(_ipv6_replacement, segment)
    segment = CARD_RE.sub(REDACTED, segment)
    return PHONE_RE.sub(_phone_replacement, segment)


def _outside_protected(text: str, transform: Callable[[str], str]) -> str:
    parts: list[str] = []
    pos = 0
    for match in _PROTECTED_RE.finditer(text):
        parts.append(transform(text[pos : match.start()]))
        parts.append(match.group(0))
        pos = match.end()
    parts.append(transform(text[pos:]))
    return "".join(parts)


def _redact_once(text: str) -> str:
    text = URL_CREDENTIALS_RE.sub(lambda m: f"{m.group('prefix')}{REDACTED}@", text)
    text = API_KEY_RE.sub(REDACTED, text)
    text = JWT_RE.sub(REDACTED, text)
    text = BEARER_RE.sub(lambda m: f"{m.group('scheme')}{REDACTED}", text)
    text = _redact_key_values(text)
    text = EMAIL_RE.sub(_mask_email_match, text)
    return _outside_protected(text, _redact_numbers)


def redact_text(text: Any) -> str:
    """Pure: mask emails and replace secrets, card-like numbers, phones and IPs in ``text``."""
    current = text if isinstance(text, str) else str(text)
    for _ in range(_MAX_PASSES):
        following = _redact_once(current)
        if following == current:
            break
        current = following
    return current


# ------------------------------------------------------------- structured


def _redact_value(value: Any, depth: int) -> Any:
    if depth > _MAX_DEPTH:
        return REDACTED
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, (bytes, bytearray)):
        return redact_text(bytes(value).decode("utf-8", errors="replace"))
    if isinstance(value, Mapping):
        out: dict[Any, Any] = {}
        for key, item in value.items():
            new_key = redact_text(key) if isinstance(key, str) else key
            out[new_key] = _mask_value(item) if is_sensitive_key(key) else _redact_value(item, depth + 1)
        return out
    if isinstance(value, list):
        return [_redact_value(item, depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_value(item, depth + 1) for item in value)
    if isinstance(value, (set, frozenset)):
        items = (_redact_value(item, depth + 1) for item in value)
        return frozenset(items) if isinstance(value, frozenset) else set(items)
    return redact_text(str(value))


def redact(record: Any) -> Any:
    """Pure: redacted copy of ``record`` (a string, mapping, sequence or scalar).

    Mapping keys are redacted as text; values under a sensitive key are
    replaced with :data:`REDACTED`; strings go through :func:`redact_text`;
    ``bool``/``int``/``float``/``None`` are returned unchanged; any other
    object is converted with ``str()`` and redacted. Errors raised while
    converting an object propagate to the caller.
    """
    return _redact_value(record, 0)


# ----------------------------------------------------------------- logging

_STANDARD_ATTRS: frozenset[str] = frozenset(
    logging.LogRecord("", logging.INFO, "", 0, "", (), None).__dict__
) | {"message", "asctime", "taskName"}
_COMPONENT_UNSAFE_RE = re.compile(r"[^\w.\-]", re.ASCII)


def _utc_timestamp(created: float) -> str:
    stamp = datetime.fromtimestamp(created, tz=timezone.utc).isoformat(timespec="milliseconds")
    return stamp.replace("+00:00", "Z")


def replacement_record(level: str, component: str, created: float) -> dict[str, str]:
    """The only content kept when redaction fails (Req 20.9)."""
    return {
        "level": level,
        "timestamp": _utc_timestamp(created),
        "component": component,
        "message": REDACTION_FAILED,
    }


def _replace_with_failure(record: logging.LogRecord) -> None:
    """Discard every field of ``record`` except level, time and component."""
    fields = record.__dict__
    levelno = fields.get("levelno")
    levelno = levelno if isinstance(levelno, int) else logging.ERROR
    name = fields.get("name")
    component = _COMPONENT_UNSAFE_RE.sub("_", name)[:200] if isinstance(name, str) and name else "unknown"
    created = fields.get("created")
    created = float(created) if isinstance(created, (int, float)) else time.time()

    levelname = logging.getLevelName(levelno)
    summary = replacement_record(levelname, component, created)
    message = (
        f"{REDACTION_FAILED} (level={summary['level']} component={summary['component']} "
        f"utc={summary['timestamp']})"
    )
    fresh = logging.LogRecord(component, levelno, "", 0, message, (), None)
    fresh.__dict__.update(
        {
            "created": created,
            "msecs": (created - int(created)) * 1000,
            "component": component,
            "utc_timestamp": summary["timestamp"],
            "redaction_failed": True,
        }
    )
    record.__dict__.clear()
    record.__dict__.update(fresh.__dict__)


class RedactingFilter(logging.Filter):
    """Redacts each record in place; never blocks a record except as a last resort.

    Args:
        redactor: structured redaction function, :func:`redact` by default.
            Its result for a string is used as the new text.
    """

    def __init__(self, redactor: Callable[[Any], Any] = redact) -> None:
        super().__init__()
        self._redact = redactor

    def _text(self, value: str) -> str:
        result = self._redact(value)
        return result if isinstance(result, str) else str(result)

    def _redact_template(self, template: str) -> str:
        """Redact the literal text of a %-style template; placeholders (``%s``, ``%(name)d``) stay intact."""
        pieces = _PLACEHOLDER_SPLIT_RE.split(template)  # literal text at even indexes, placeholders at odd
        return "".join(piece if index % 2 else self._text(piece) for index, piece in enumerate(pieces))

    def _redact_args(self, args: Any) -> Any:
        if isinstance(args, Mapping):
            return {
                key: _mask_value(value) if is_sensitive_key(key) else self._redact(value)
                for key, value in args.items()
            }
        return tuple(self._redact(value) for value in args)

    def _message_parts(self, record: logging.LogRecord) -> tuple[Any, Any, str]:
        """``(msg, args, message)`` for the record after redaction.

        Records from :data:`ARGS_READ_BY_FORMATTER` keep their args, each redacted, because their
        formatter unpacks them (uvicorn's access formatter reads five). The template is kept only when
        the text it renders holds nothing left to redact. Every other record gets the redacted
        rendered message and no args.
        """
        if record.args and record.name in ARGS_READ_BY_FORMATTER:
            template = self._redact_template(record.msg) if isinstance(record.msg, str) else record.msg
            args = self._redact_args(record.args)
            rendered = template % args
            if self._text(rendered) == rendered:
                return template, args, rendered
        message = self._text(record.getMessage())
        return message, (), message

    def _apply(self, record: logging.LogRecord) -> None:
        # Compute everything first so a failure leaves nothing half-written.
        msg, args, message = self._message_parts(record)
        updates: dict[str, Any] = {"msg": msg, "args": args, "exc_info": None}

        exc_text = record.exc_text
        if record.exc_info and not exc_text:
            exc_text = logging.Formatter().formatException(record.exc_info)
        if exc_text:
            updates["exc_text"] = self._text(exc_text)
        if record.stack_info:
            updates["stack_info"] = self._text(record.stack_info)
        if "message" in record.__dict__:
            updates["message"] = message

        for key, value in record.__dict__.items():
            if key in _STANDARD_ATTRS:
                continue
            updates[key] = _mask_value(value) if is_sensitive_key(key) else self._redact(value)
        record.__dict__.update(updates)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            self._apply(record)
        except Exception:  # noqa: BLE001 - any failure must not leak the original
            try:
                _replace_with_failure(record)
            except Exception:  # noqa: BLE001 - drop rather than write the original
                return False
        return True


# Loggers whose records must pass the filter (Req 20.3). Logger-level filters only see
# records created on that logger, so the filter is also put on each logger's handlers,
# which covers records propagated from child loggers (``ddi_ai.*`` -> root).
DEFAULT_REDACTED_LOGGERS: tuple[str, ...] = (
    "",  # root
    "celery",
    "celery.task",
    "celery.worker",
    "celery.app.trace",
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
    "gunicorn.error",
    "gunicorn.access",
)


def _has_redacting_filter(target: logging.Filterer) -> bool:
    return any(isinstance(f, RedactingFilter) for f in target.filters)


def install_redacting_filter(
    loggers: Iterable[str | logging.Logger] = DEFAULT_REDACTED_LOGGERS,
) -> int:
    """Install one :class:`RedactingFilter` on each logger and each of its handlers. Idempotent.

    Call again after handlers are added (e.g. Celery's logging setup). Returns
    the number of loggers and handlers that received a new filter.
    """
    added = 0
    for item in loggers:
        target = item if isinstance(item, logging.Logger) else logging.getLogger(item or None)
        for filterer in (target, *target.handlers):
            if not _has_redacting_filter(filterer):
                filterer.addFilter(RedactingFilter())
                added += 1
    return added


__all__ = [
    "API_KEY_RE",
    "BEARER_RE",
    "DEFAULT_REDACTED_LOGGERS",
    "CARD_RE",
    "EMAIL_MASK",
    "EMAIL_RE",
    "IPV4_RE",
    "JWT_RE",
    "PHONE_RE",
    "REDACTED",
    "REDACTION_FAILED",
    "RedactingFilter",
    "URL_CREDENTIALS_RE",
    "install_redacting_filter",
    "is_sensitive_key",
    "mask_email",
    "redact",
    "redact_text",
    "replacement_record",
]
