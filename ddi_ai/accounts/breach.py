"""Breached-password check against Pwned Passwords (Req 17.2, 17.11).

k-anonymity range query: the password is hashed with SHA-1 locally, only the
first 5 hex characters are sent (``GET /range/{prefix}``), and the returned
``SUFFIX:COUNT`` lines are compared on this server. The full hash never leaves
the process. ``Add-Padding: true`` asks the API to pad responses with zero-count
decoys so the response size does not reveal the prefix bucket; zero counts are
treated as "not found".

Fails open (Req 17.11): when the query errors, returns a non-200 status, returns
an unreadable body or does not finish within ``auth.breach_check.timeout_s``
(default 3 s, wall-clock bound over the whole request), :meth:`BreachChecker.check`
returns a ``skipped`` result and records ``breach_check_skipped`` (a warning log
plus the optional ``on_skipped`` callback, which the Auth_Service uses for its
own record). The caller then accepts the password if it meets
:mod:`ddi_ai.accounts.password_policy`.

Nothing here logs, returns or raises the password, its hash or the hash
prefix; skip reasons are fixed strings or exception class names. Note that
httpx's own INFO request log includes the request URL (and so the 5-char
prefix, which by design is shared by many passwords); the log redaction
pipeline covers that logger.

Registered in :data:`ddi_ai.security.egress.EGRESS_CLIENTS` as ``hibp``.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any

import httpx

from ddi_ai.config.schema import DEFAULT_APP_NAME

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.config.schema import AppConfig

__all__ = [
    "BREACHED_MESSAGE",
    "BREACH_CHECK_SKIPPED",
    "HIBP_RANGE_URL",
    "BreachChecker",
    "BreachResult",
    "BreachStatus",
    "breach_count",
    "sha1_prefix_suffix",
]

logger = logging.getLogger(__name__)

HIBP_RANGE_URL = "https://api.pwnedpasswords.com/range/"
DEFAULT_TIMEOUT_S = 3.0
PREFIX_LENGTH = 5


def auth_user_agent(app_name: str) -> str:
    """``<app.name>-Auth-Service`` with spaces replaced by hyphens (Req 4.4)."""
    return f"{app_name.replace(' ', '-')}-Auth-Service"


# Used when no configuration is given: the default app.name.
USER_AGENT = auth_user_agent(DEFAULT_APP_NAME)

# Event name recorded when the check is skipped (Req 17.11).
BREACH_CHECK_SKIPPED = "breach_check_skipped"

# Shown next to the password field when the password is in the corpus (Req 17.2).
BREACHED_MESSAGE = (
    "This password appears in known data breaches. Choose a different password."
)


class BreachStatus(str, Enum):
    CLEAN = "clean"  # queried, not in the corpus
    BREACHED = "breached"  # queried, found: reject the password
    SKIPPED = "skipped"  # query failed or timed out: fail open
    DISABLED = "disabled"  # auth.breach_check.enabled is false: not queried


@dataclass(frozen=True, slots=True)
class BreachResult:
    status: BreachStatus
    skip_reason: str | None = None

    @property
    def breached(self) -> bool:
        return self.status is BreachStatus.BREACHED

    @property
    def skipped(self) -> bool:
        return self.status is BreachStatus.SKIPPED

    @property
    def code(self) -> str | None:
        """Error code for a rejected password, else ``None``."""
        return "password_breached" if self.breached else None

    @property
    def message(self) -> str | None:
        return BREACHED_MESSAGE if self.breached else None


def sha1_prefix_suffix(password: str) -> tuple[str, str]:
    """Upper-case SHA-1 hex of the UTF-8 password split into (5-char prefix, 35-char suffix)."""
    digest = hashlib.sha1(password.encode("utf-8"), usedforsecurity=False).hexdigest().upper()
    return digest[:PREFIX_LENGTH], digest[PREFIX_LENGTH:]


class _MalformedResponse(Exception):
    """Range response had no parseable ``SUFFIX:COUNT`` line."""


class _UnexpectedStatus(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(status_code)
        self.status_code = status_code


def breach_count(body: str, suffix: str) -> int:
    """Count for ``suffix`` in a range response body; 0 when absent or padding.

    Raises :class:`_MalformedResponse` when no line parses, so an HTML error page
    served with 200 counts as a failed query rather than a clean result.
    """
    wanted = suffix.upper()
    parsed_any = False
    for line in body.splitlines():
        candidate, sep, count = line.strip().partition(":")
        if not sep:
            continue
        try:
            value = int(count.strip())
        except ValueError:
            continue
        parsed_any = True
        if candidate.strip().upper() == wanted:
            return max(value, 0)
    if not parsed_any:
        raise _MalformedResponse
    return 0


@functools.lru_cache(maxsize=1)
def _ssl_context() -> ssl.SSLContext | None:
    """OS certificate store via ``truststore`` when available (same as research.search)."""
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:  # ImportError or unsupported platform: httpx default verification
        return None


class BreachChecker:
    """Checks a password against the breached-password corpus.

    ``client`` (shared ``httpx.AsyncClient``) or ``transport`` (tests:
    ``httpx.MockTransport``) may be injected; otherwise a client is opened per
    call. ``on_skipped(reason)`` is called once per skipped check.
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        url: str = HIBP_RANGE_URL,
        on_skipped: Callable[[str], Any] | None = None,
        user_agent: str = USER_AGENT,
    ) -> None:
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        self.enabled = enabled
        self.timeout_s = float(timeout_s)
        self._client = client
        self._transport = transport
        self._url = url if url.endswith("/") else url + "/"
        self._on_skipped = on_skipped
        self._user_agent = user_agent

    @classmethod
    def from_config(cls, config: AppConfig | None = None, **kwargs: Any) -> BreachChecker:
        """Build from ``auth.breach_check`` (``enabled``, ``timeout_s``) and ``app.name`` (User-Agent)."""
        if config is None:
            from ddi_ai.config.loader import get_config

            config = get_config()
        section = config.auth.breach_check
        kwargs.setdefault("user_agent", auth_user_agent(config.app.name))
        return cls(enabled=section.enabled, timeout_s=section.timeout_s, **kwargs)

    async def check(self, password: str) -> BreachResult:
        """Query the corpus. Never raises for network or response problems."""
        if not self.enabled:
            return BreachResult(BreachStatus.DISABLED)
        prefix, suffix = sha1_prefix_suffix(password)
        try:
            body = await asyncio.wait_for(self._fetch(prefix), timeout=self.timeout_s)
            count = breach_count(body, suffix)
        except (TimeoutError, httpx.TimeoutException):
            return self._skip("timeout")
        except _UnexpectedStatus as exc:
            return self._skip(f"http_{exc.status_code}")
        except _MalformedResponse:
            return self._skip("malformed_response")
        except Exception as exc:  # any other query failure fails open (Req 17.11)
            return self._skip(type(exc).__name__)
        return BreachResult(BreachStatus.BREACHED if count > 0 else BreachStatus.CLEAN)

    async def _fetch(self, prefix: str) -> str:
        headers = {"Add-Padding": "true", "User-Agent": self._user_agent}
        url = self._url + prefix
        if self._client is not None:
            response = await self._client.get(url, headers=headers, timeout=self.timeout_s)
        else:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=self.timeout_s,
                follow_redirects=False,
                verify=_ssl_context() or True,
            ) as client:
                response = await client.get(url, headers=headers)
        if response.status_code != 200:
            raise _UnexpectedStatus(response.status_code)
        return response.text

    def _skip(self, reason: str) -> BreachResult:
        # Reason is a fixed string or an exception class name: no password, hash or prefix.
        logger.warning(
            "%s reason=%s",
            BREACH_CHECK_SKIPPED,
            reason,
            extra={"event": BREACH_CHECK_SKIPPED, "reason": reason},
        )
        if self._on_skipped is not None:
            try:
                self._on_skipped(reason)
            except Exception:
                logger.warning("%s callback failed", BREACH_CHECK_SKIPPED)
        return BreachResult(BreachStatus.SKIPPED, skip_reason=reason)
