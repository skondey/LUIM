"""Web search and page fetching for the research agent (Req 4.1, 2.1).

Pieces:

* :class:`BraveSearch` queries the Brave Search API (``BRAVE_SEARCH_API_KEY``).
  This is the default when the key is configured.
* :class:`DuckDuckGoSearch` queries DuckDuckGo's HTML endpoint (no API key).
  Fallback only: DuckDuckGo often answers bots with an HTTP 202 challenge.
* :class:`HttpPageFetcher` downloads a page with an SSRF guard, size cap and
  content-type allow-list (HTML, plain text, Markdown, PDF), then extracts
  title, clean text and publish date. Owned clients verify TLS against the
  OS certificate store via ``truststore`` when available. Wikipedia article
  URLs are fetched through the Wikipedia REST HTML API. Sites behind bot
  protection (e.g. Cloudflare 403s) are not worked around; they are skipped.
* :class:`BrowserlessPageFetcher` (optional) renders JS-heavy pages through
  Browserless.io. Only used when constructed explicitly with an API key.
* :class:`InMemorySearchCache` / :class:`FileSearchCache` cache search
  results and pages as JSON with a TTL.
* :class:`WebResearchTool` ties it together for the research agent.

CLI::

    python -m ddi_ai.research.search "Docker tutorial" --max 5 --fetch

SSRF note: hosts are resolved and checked before each request (including every
redirect hop). The HTTP client resolves the name again when connecting, so a
DNS-rebinding attacker could still race the check; that residual risk is
accepted for this tool, which only fetches URLs returned by the search engine.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import functools
import hashlib
import html
import ipaddress
import json
import logging
import re
import socket
import ssl
import sys
import time
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import httpx

from ddi_ai.config.schema import DEFAULT_APP_NAME
from ddi_ai.models.base import utc_now
from ddi_ai.research.extract import (
    extract_html,
    extract_markdown,
    extract_pdf,
    extract_plain_text,
    parse_ddg_html,
)
from ddi_ai.research.types import PageContent, SearchResult
from ddi_ai.storage.files import FileStorage

if TYPE_CHECKING:
    from ddi_ai.config.schema import AppConfig

logger = logging.getLogger("ddi_ai.research")

def research_user_agent(app_name: str, contact: str | None) -> str:
    """Descriptive User-Agent with the contact, per the Wikimedia User-Agent policy (Req 4.8).

    Starts with ``app.name`` (spaces replaced by hyphens). The contact is an http(s) URL or an
    email address; without one the comment names no contact. Generic "bot" agents get HTTP 403
    from Wikipedia and some .edu/.gov sites, so the comment always describes the research.
    """
    name = app_name.replace(" ", "-")
    contact_part = f"+{contact}; " if contact else ""
    return f"{name}/0.1 ({contact_part}educational course research) httpx/{httpx.__version__}"


def research_contact(config: AppConfig) -> str | None:
    """``research.user_agent_contact``, else ``app.public_base_url``, else ``None`` (Req 4.8)."""
    return config.research.user_agent_contact or config.app.public_base_url


def research_user_agent_for(config: AppConfig) -> str:
    """The research User-Agent for the configured ``app.name`` and contact."""
    return research_user_agent(config.app.name, research_contact(config))


# Used when no configuration is given: the default app name and no contact.
USER_AGENT = research_user_agent(DEFAULT_APP_NAME, None)
_WIKIPEDIA_HOST_RE = re.compile(r"^([a-z][a-z0-9-]*)\.wikipedia\.org$")
# Non-article namespaces: leave these on the normal fetch path.
_WIKIPEDIA_NAMESPACES = frozenset(
    {
        "special", "file", "image", "category", "talk", "user", "user_talk", "wikipedia",
        "help", "portal", "template", "draft", "module", "mediawiki", "media",
    }
)
DDG_HTML_URL = "https://html.duckduckgo.com/html/"
BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
BRAVE_MAX_COUNT = 20
_TAG_RE = re.compile(r"<[^>]+>")
MARKDOWN_CONTENT_TYPES = frozenset({"text/markdown", "text/x-markdown"})
PDF_CONTENT_TYPES = frozenset({"application/pdf", "application/x-pdf"})
ALLOWED_CONTENT_TYPES = frozenset(
    {"text/html", "application/xhtml+xml", "text/plain"}
    | MARKDOWN_CONTENT_TYPES
    | PDF_CONTENT_TYPES
)
FETCH_ACCEPT = (
    "text/html,application/xhtml+xml,text/markdown;q=0.9,text/plain;q=0.9,application/pdf;q=0.8"
)
REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})


# -- errors -----------------------------------------------------------------


class ResearchError(Exception):
    """Base class for research tool failures."""


class SearchError(ResearchError):
    """The search provider failed (network error, blocked, bad status)."""


class FetchError(ResearchError):
    """A page could not be fetched."""


class UnsafeURLError(FetchError):
    """The URL targets a disallowed scheme or a non-public address."""


class UnsupportedContentError(FetchError):
    """The response content type is not HTML, plain text, Markdown or PDF."""


# -- protocols --------------------------------------------------------------


@runtime_checkable
class SearchProvider(Protocol):
    async def search(self, query: str, max_results: int = 10) -> list[SearchResult]: ...


@runtime_checkable
class PageFetcher(Protocol):
    async def fetch(self, url: str) -> PageContent: ...


@runtime_checkable
class SearchCache(Protocol):
    def get_search(self, query: str, max_results: int) -> list[SearchResult] | None: ...

    def set_search(self, query: str, max_results: int, results: list[SearchResult]) -> None: ...

    def get_page(self, url: str) -> PageContent | None: ...

    def set_page(self, url: str, page: PageContent) -> None: ...


# -- SSRF guard -------------------------------------------------------------


async def resolve_host(host: str, port: int) -> list[str]:
    """Resolve ``host`` to IP strings (runs getaddrinfo off the event loop).

    Module-level so tests can monkeypatch it and never touch DNS.
    """
    infos = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


def is_public_ip(value: str) -> bool:
    """True only for globally routable unicast addresses."""
    try:
        addr = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
        or not addr.is_global
    )


async def ensure_safe_url(url: str, *, allow_private: bool = False) -> None:
    """Raise :class:`UnsafeURLError` unless ``url`` is http(s) to a public host."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise UnsafeURLError(f"Invalid URL: {url!r}") from exc
    if parts.scheme not in ("http", "https"):
        raise UnsafeURLError(f"Only http/https URLs are allowed: {url!r}")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise UnsafeURLError(f"URL has no host: {url!r}")
    if allow_private:
        return
    if host == "localhost" or host.endswith(".localhost"):
        raise UnsafeURLError(f"Refusing to fetch local host: {host}")
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            addresses = await resolve_host(host, port or (443 if parts.scheme == "https" else 80))
        except (OSError, UnicodeError) as exc:
            raise FetchError(f"Could not resolve host {host}: {exc}") from exc
    if not addresses:
        raise FetchError(f"Host {host} did not resolve")
    for address in addresses:
        if not is_public_ip(address):
            raise UnsafeURLError(f"Refusing to fetch non-public address {address} ({host})")


# -- helpers ----------------------------------------------------------------


@functools.lru_cache(maxsize=1)
def _ssl_context() -> ssl.SSLContext | None:
    """TLS context backed by the OS certificate store (via ``truststore``).

    certifi's bundle can miss intermediates that the OS store has (seen on
    Windows: CERTIFICATE_VERIFY_FAILED). Returns None when truststore is
    unavailable, meaning "use httpx's default verification". Verification is
    never disabled.
    """
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception as exc:  # ImportError, or an unsupported platform
        logger.info(
            "truststore unavailable (%s); using httpx default certificate verification",
            type(exc).__name__,
        )
        return None


@contextlib.asynccontextmanager
async def _client_scope(
    client: httpx.AsyncClient | None, timeout: float
) -> AsyncIterator[httpx.AsyncClient]:
    if client is not None:
        yield client
        return
    verify: ssl.SSLContext | bool = _ssl_context() or True
    async with httpx.AsyncClient(
        timeout=timeout, follow_redirects=False, verify=verify
    ) as owned:
        yield owned


async def _read_capped(response: httpx.Response, max_bytes: int) -> tuple[bytes, bool]:
    """Read a streamed body, stopping at ``max_bytes``. Returns (body, truncated)."""
    buf = bytearray()
    async for chunk in response.aiter_bytes():
        remaining = max_bytes - len(buf)
        if len(chunk) > remaining:
            buf.extend(chunk[:remaining])
            return bytes(buf), True
        buf.extend(chunk)
    return bytes(buf), False


def _decode(body: bytes, encoding: str | None) -> str:
    try:
        return body.decode(encoding or "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def build_page_content(
    *,
    url: str,
    final_url: str,
    body: str | bytes,
    mime: str,
    fetched_at: datetime,
    rendered: bool = False,
    truncated: bool = False,
) -> PageContent:
    """Run extraction on a body and wrap it in :class:`PageContent`.

    ``body`` is decoded text, except for PDF types where it must be the raw
    bytes. PDF parsing is CPU-bound; async callers should run this in a
    thread. Raises ValueError when a PDF cannot be used.
    """
    if mime in PDF_CONTENT_TYPES:
        if not isinstance(body, bytes):
            raise TypeError("PDF body must be bytes")
        extracted = extract_pdf(body)
    elif isinstance(body, bytes):
        raise TypeError("Non-PDF body must be decoded text")
    elif mime == "text/plain":
        extracted = extract_plain_text(body)
    elif mime in MARKDOWN_CONTENT_TYPES:
        extracted = extract_markdown(body)
    else:
        extracted = extract_html(body)
    title = extracted.title
    if not title:
        path = urlsplit(final_url).path.rstrip("/")
        title = path.rsplit("/", 1)[-1] or (urlsplit(final_url).hostname or final_url)
    return PageContent(
        url=url,
        final_url=final_url,
        title=title,
        text=extracted.text,
        published_at=extracted.published_at,
        fetched_at=fetched_at,
        rendered=rendered,
        truncated=truncated or extracted.text_truncated,
    )


def normalize_query(query: str) -> str:
    return " ".join(query.split()).lower()


def search_cache_key(query: str, max_results: int) -> str:
    raw = f"{normalize_query(query)}\n{max_results}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def page_cache_key(url: str) -> str:
    return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()


def _dedupe_key(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def wikipedia_rest_url(url: str) -> str | None:
    """Map a ``https://<lang>.wikipedia.org/wiki/<Title>`` article URL to the REST HTML API.

    Returns ``https://<lang>.wikipedia.org/api/rest_v1/page/html/<Title>``, or
    None when ``url`` is not a plain article URL (other hosts, query strings,
    non-article namespaces such as ``Special:``).
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = (parts.hostname or "").rstrip(".").lower()
    match = _WIKIPEDIA_HOST_RE.match(host)
    if (
        parts.scheme not in ("http", "https")
        or not match
        or parts.query
        or not parts.path.startswith("/wiki/")
    ):
        return None
    title = unquote(parts.path[len("/wiki/"):]).replace(" ", "_").strip("_")
    if not title:
        return None
    namespace, sep, _ = title.partition(":")
    if sep and namespace.lower() in _WIKIPEDIA_NAMESPACES:
        return None
    encoded = quote(title, safe="()',!")  # "/" in titles (AC/DC) must be %2F
    return f"https://{match.group(1)}.wikipedia.org/api/rest_v1/page/html/{encoded}"


# -- search -----------------------------------------------------------------


class DuckDuckGoSearch:
    """Search via DuckDuckGo's HTML endpoint.

    ``delay_seconds`` spaces consecutive requests from this instance so we stay
    polite. One retry after ``retry_backoff`` seconds on 429/5xx.
    """

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        delay_seconds: float = 1.0,
        *,
        retry_backoff: float = 2.0,
        timeout: float = 15.0,
        user_agent: str = USER_AGENT,
    ) -> None:
        self._client = client
        self.delay_seconds = delay_seconds
        self.retry_backoff = retry_backoff
        self.timeout = timeout
        self.user_agent = user_agent
        self._lock = asyncio.Lock()
        self._last_request = 0.0

    async def _throttle(self) -> None:
        wait = self.delay_seconds - (time.monotonic() - self._last_request)
        if self._last_request and wait > 0:
            await asyncio.sleep(wait)
        self._last_request = time.monotonic()

    async def search(self, query: str, max_results: int = 10) -> list[SearchResult]:
        query = " ".join(query.split())
        if not query:
            raise ValueError("Search query must not be empty")
        if max_results < 1:
            return []
        headers = {"User-Agent": self.user_agent, "Referer": "https://html.duckduckgo.com/"}
        async with self._lock, _client_scope(self._client, self.timeout) as client:
            for attempt in range(2):
                await self._throttle()
                try:
                    resp = await client.post(DDG_HTML_URL, data={"q": query}, headers=headers)
                except httpx.HTTPError as exc:
                    raise SearchError(f"DuckDuckGo request failed: {exc!r}") from exc
                status = resp.status_code
                if status == 202:
                    # Bot challenge page; retrying does not help.
                    raise SearchError(
                        "DuckDuckGo blocked the request (HTTP 202 bot challenge); "
                        "configure BRAVE_SEARCH_API_KEY"
                    )
                if (status == 429 or status >= 500) and attempt == 0:
                    logger.info("DuckDuckGo returned %s; retrying once", status)
                    await asyncio.sleep(self.retry_backoff)
                    continue
                if status != 200:
                    raise SearchError(f"DuckDuckGo returned HTTP {status}")
                return parse_ddg_html(resp.text, max_results)
        raise SearchError("DuckDuckGo search failed")  # pragma: no cover


def _clean_text(value: object) -> str:
    """Strip HTML tags (Brave wraps matches in ``<strong>``) and unescape entities."""
    if not isinstance(value, str):
        return ""
    return " ".join(html.unescape(_TAG_RE.sub("", value)).split())


def parse_brave_json(data: object, max_results: int = 10) -> list[SearchResult]:
    """Turn a Brave ``/web/search`` JSON body into ranked results."""
    web = data.get("web") if isinstance(data, dict) else None
    items = web.get("results") if isinstance(web, dict) else None
    if not isinstance(items, list):
        return []
    results: list[SearchResult] = []
    seen: set[str] = set()
    for item in items:
        if len(results) >= max_results:
            break
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https"):
            continue
        key = _dedupe_key(url)
        if key in seen:
            continue
        seen.add(key)
        results.append(
            SearchResult(
                title=_clean_text(item.get("title")) or url,
                url=url,
                snippet=_clean_text(item.get("description")),
                source="brave",
                rank=len(results) + 1,
            )
        )
    return results


class BraveSearch:
    """Search via the Brave Search API (``X-Subscription-Token`` auth).

    One retry after ``retry_backoff`` seconds on 429/5xx. The API key never
    appears in ``repr`` or error messages.
    """

    def __init__(
        self,
        api_key: str,
        client: httpx.AsyncClient | None = None,
        *,
        timeout: float = 15.0,
        retry_backoff: float = 2.0,
        user_agent: str = USER_AGENT,
    ) -> None:
        if not api_key:
            raise ValueError("Brave Search API key is required")
        self._api_key = api_key
        self._client = client
        self.timeout = timeout
        self.retry_backoff = retry_backoff
        self.user_agent = user_agent

    def __repr__(self) -> str:
        return "BraveSearch(api_key='***')"

    async def search(self, query: str, max_results: int = 10) -> list[SearchResult]:
        query = " ".join(query.split())
        if not query:
            raise ValueError("Search query must not be empty")
        if max_results < 1:
            return []
        params = {"q": query, "count": str(min(max_results, BRAVE_MAX_COUNT))}
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "X-Subscription-Token": self._api_key,
            "User-Agent": self.user_agent,
        }
        async with _client_scope(self._client, self.timeout) as client:
            for attempt in range(2):
                try:
                    resp = await client.get(BRAVE_SEARCH_URL, params=params, headers=headers)
                except httpx.HTTPError as exc:
                    # Only the type name: exception text could echo request details.
                    raise SearchError(f"Brave Search request failed: {type(exc).__name__}") from None
                status = resp.status_code
                if status in (401, 403):
                    raise SearchError(f"Brave Search rejected the API key (HTTP {status})")
                if status == 429 or status >= 500:
                    if attempt == 0:
                        logger.info("Brave Search returned %s; retrying once", status)
                        await asyncio.sleep(self.retry_backoff)
                        continue
                    raise SearchError(f"Brave Search returned HTTP {status} after retry")
                if status != 200:
                    raise SearchError(f"Brave Search returned HTTP {status}")
                try:
                    data = resp.json()
                except ValueError:
                    raise SearchError("Brave Search returned invalid JSON") from None
                return parse_brave_json(data, max_results)
        raise SearchError("Brave Search failed")  # pragma: no cover


def default_search_provider(config: AppConfig | None = None, *, user_agent: str = USER_AGENT) -> SearchProvider:
    """Brave when ``BRAVE_SEARCH_API_KEY`` is configured, else DuckDuckGo (with a warning).

    With ``config=None`` the process config is loaded lazily; config errors
    fall back to DuckDuckGo.
    """
    if config is None:
        try:
            from ddi_ai.config.loader import get_config

            config = get_config()
        except Exception as exc:  # config problems should not block research
            logger.warning(
                "Could not load config (%s); falling back to DuckDuckGo search", type(exc).__name__
            )
            config = None
    secret: Any = config.secrets.brave_search_api_key if config is not None else None
    key = secret.get_secret_value().strip() if secret is not None else ""
    if key:
        return BraveSearch(key, user_agent=user_agent)
    logger.warning(
        "BRAVE_SEARCH_API_KEY is not set; using DuckDuckGo, which often blocks automated requests"
    )
    return DuckDuckGoSearch(user_agent=user_agent)


def provider_name(provider: object) -> str:
    """Short label for CLI output (``brave`` / ``duckduckgo`` / class name)."""
    if isinstance(provider, BraveSearch):
        return "brave"
    if isinstance(provider, DuckDuckGoSearch):
        return "duckduckgo"
    return type(provider).__name__


# -- fetchers ---------------------------------------------------------------


class HttpPageFetcher:
    """Fetch a page over HTTP(S) with SSRF, redirect, size and type checks."""

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        timeout: float = 15,
        max_bytes: int = 5_000_000,
        max_pdf_bytes: int = 15_000_000,
        max_redirects: int = 5,
        allow_private: bool = False,
        user_agent: str = USER_AGENT,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._client = client
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.max_pdf_bytes = max_pdf_bytes
        self.max_redirects = max_redirects
        self.allow_private = allow_private
        self.user_agent = user_agent
        self._clock = clock

    def _pdf_too_large(self, current: str) -> FetchError:
        return FetchError(
            f"PDF larger than the cap ({self.max_pdf_bytes} bytes); skipped: {current}"
        )

    async def fetch(self, url: str) -> PageContent:
        headers = {"User-Agent": self.user_agent, "Accept": FETCH_ACCEPT}
        # Wikipedia articles go through the REST HTML API (lighter, bot-friendly);
        # the original article URL stays the source URL for citations.
        rest_url = wikipedia_rest_url(url)
        current = rest_url or url
        try:
            async with _client_scope(self._client, self.timeout) as client:
                for _ in range(self.max_redirects + 1):
                    await ensure_safe_url(current, allow_private=self.allow_private)
                    request = client.build_request("GET", current, headers=headers)
                    response = await client.send(request, stream=True, follow_redirects=False)
                    try:
                        if response.status_code in REDIRECT_CODES:
                            location = response.headers.get("location")
                            if not location:
                                raise FetchError(f"Redirect without Location from {current}")
                            current = urljoin(current, location)
                            continue
                        if response.status_code >= 400:
                            raise FetchError(f"HTTP {response.status_code} for {current}")
                        ctype = response.headers.get("content-type", "")
                        mime = ctype.split(";", 1)[0].strip().lower()
                        if mime not in ALLOWED_CONTENT_TYPES:
                            raise UnsupportedContentError(
                                f"Unsupported content type {mime or '<none>'!r} for {current}"
                            )
                        if mime in PDF_CONTENT_TYPES:
                            declared = response.headers.get("content-length", "")
                            if declared.isdigit() and int(declared) > self.max_pdf_bytes:
                                raise self._pdf_too_large(current)
                            data, truncated = await _read_capped(response, self.max_pdf_bytes)
                            if truncated:
                                # A partial PDF is unparseable (xref lives at the end).
                                raise self._pdf_too_large(current)
                        else:
                            body, truncated = await _read_capped(response, self.max_bytes)
                            text = _decode(body, response.charset_encoding)
                    finally:
                        await response.aclose()
                    if mime in PDF_CONTENT_TYPES:
                        try:
                            return await asyncio.to_thread(
                                build_page_content,
                                url=url,
                                final_url=url if rest_url else current,
                                body=data,
                                mime=mime,
                                fetched_at=self._clock(),
                            )
                        except ValueError as exc:
                            raise FetchError(f"Skipped PDF {current}: {exc}") from exc
                    return build_page_content(
                        url=url,
                        final_url=url if rest_url else current,
                        body=text,
                        mime=mime,
                        fetched_at=self._clock(),
                        truncated=truncated,
                    )
                raise FetchError(f"Too many redirects fetching {url}")
        except httpx.HTTPError as exc:
            raise FetchError(f"Request failed for {current}: {exc!r}") from exc


class BrowserlessPageFetcher:
    """Optional fetcher that renders JS-heavy pages with Browserless.io.

    Calls ``POST {base_url}/content?token=...`` with ``{"url": url}`` and runs
    the normal extraction on the returned HTML. The API key is never included
    in log lines or error messages (httpx's own INFO request log would include
    the query string, so the CLI keeps the ``httpx`` logger at WARNING). Only
    the target URL is SSRF-checked; redirects happen inside Browserless.
    """

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://production-sfo.browserless.io",
        client: httpx.AsyncClient | None = None,
        *,
        timeout: float = 60,
        max_bytes: int = 5_000_000,
        clock: Callable[[], datetime] = utc_now,
        user_agent: str = USER_AGENT,
    ) -> None:
        if not api_key:
            raise ValueError("Browserless API key is required")
        self._api_key = api_key
        self.user_agent = user_agent
        self.base_url = base_url.rstrip("/")
        self._client = client
        self.timeout = timeout
        self.max_bytes = max_bytes
        self._clock = clock

    def __repr__(self) -> str:
        return f"BrowserlessPageFetcher(base_url={self.base_url!r}, api_key='***')"

    async def fetch(self, url: str) -> PageContent:
        await ensure_safe_url(url)
        endpoint = f"{self.base_url}/content"
        try:
            async with _client_scope(self._client, self.timeout) as client:
                request = client.build_request(
                    "POST",
                    endpoint,
                    params={"token": self._api_key},
                    json={"url": url},
                    headers={"User-Agent": self.user_agent, "Accept": "text/html"},
                )
                response = await client.send(request, stream=True)
                try:
                    if response.status_code >= 400:
                        raise FetchError(
                            f"Browserless returned HTTP {response.status_code} for {url}"
                        )
                    body, truncated = await _read_capped(response, self.max_bytes)
                    text = _decode(body, response.charset_encoding)
                finally:
                    await response.aclose()
        except httpx.HTTPError as exc:
            # Do not include exc details: they can carry the request URL (token).
            raise FetchError(f"Browserless request failed for {url}: {type(exc).__name__}") from None
        return build_page_content(
            url=url,
            final_url=url,
            body=text,
            mime="text/html",
            fetched_at=self._clock(),
            rendered=True,
            truncated=truncated,
        )


# -- caches -----------------------------------------------------------------


class _JsonTTLCache:
    """Shared logic: JSON envelopes ``{"stored_at": iso, "data": ...}`` with TTL."""

    def __init__(self, ttl_seconds: float, clock: Callable[[], datetime]) -> None:
        self.ttl = timedelta(seconds=ttl_seconds)
        self._clock = clock

    # backend hooks
    def _read(self, kind: str, key: str) -> str | None:
        raise NotImplementedError

    def _write(self, kind: str, key: str, payload: str) -> None:
        raise NotImplementedError

    def _remove(self, kind: str, key: str) -> None:
        raise NotImplementedError

    def _load(self, kind: str, key: str) -> object | None:
        raw = self._read(kind, key)
        if raw is None:
            return None
        try:
            envelope = json.loads(raw)
            stored_at = datetime.fromisoformat(envelope["stored_at"])
            data = envelope["data"]
        except (ValueError, KeyError, TypeError):
            logger.debug("Discarding unreadable cache entry %s/%s", kind, key)
            self._remove(kind, key)
            return None
        if self._clock() - stored_at > self.ttl:
            self._remove(kind, key)
            return None
        return data

    def _store(self, kind: str, key: str, data: object) -> None:
        envelope = {"stored_at": self._clock().isoformat(), "data": data}
        self._write(kind, key, json.dumps(envelope, ensure_ascii=False))

    def get_search(self, query: str, max_results: int) -> list[SearchResult] | None:
        data = self._load("search", search_cache_key(query, max_results))
        if not isinstance(data, list):
            return None
        try:
            return [SearchResult.from_dict(item) for item in data]
        except ValueError:
            return None

    def set_search(self, query: str, max_results: int, results: list[SearchResult]) -> None:
        self._store("search", search_cache_key(query, max_results), [r.to_dict() for r in results])

    def get_page(self, url: str) -> PageContent | None:
        data = self._load("pages", page_cache_key(url))
        if not isinstance(data, dict):
            return None
        try:
            return PageContent.from_dict(data)
        except ValueError:
            return None

    def set_page(self, url: str, page: PageContent) -> None:
        self._store("pages", page_cache_key(url), page.to_dict())


class InMemorySearchCache(_JsonTTLCache):
    """Process-local cache (default TTL one day)."""

    def __init__(
        self, ttl_seconds: float = 86400, clock: Callable[[], datetime] = utc_now
    ) -> None:
        super().__init__(ttl_seconds, clock)
        self._data: dict[tuple[str, str], str] = {}

    def _read(self, kind: str, key: str) -> str | None:
        return self._data.get((kind, key))

    def _write(self, kind: str, key: str, payload: str) -> None:
        self._data[(kind, key)] = payload

    def _remove(self, kind: str, key: str) -> None:
        self._data.pop((kind, key), None)


class FileSearchCache(_JsonTTLCache):
    """Cache persisted through a :class:`FileStorage` backend.

    Layout: ``{prefix}search/<sha256>.json`` and ``{prefix}pages/<sha256>.json``.
    Semantic caching of fetched content in the RAG store comes in task 23;
    this cache only avoids repeat network calls.
    """

    def __init__(
        self,
        storage: FileStorage,
        prefix: str = "research-cache/",
        ttl_seconds: float = 86400,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        super().__init__(ttl_seconds, clock)
        self.storage = storage
        self.prefix = prefix.strip("/") + "/" if prefix.strip("/") else ""

    def _key(self, kind: str, key: str) -> str:
        return f"{self.prefix}{kind}/{key}.json"

    def _read(self, kind: str, key: str) -> str | None:
        path = self._key(kind, key)
        try:
            if not self.storage.exists(path):
                return None
            return self.storage.read_bytes(path).decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Cache read failed for %s: %s", path, exc)
            return None

    def _write(self, kind: str, key: str, payload: str) -> None:
        path = self._key(kind, key)
        try:
            self.storage.save(path, payload.encode("utf-8"))
        except OSError as exc:
            logger.warning("Cache write failed for %s: %s", path, exc)

    def _remove(self, kind: str, key: str) -> None:
        with contextlib.suppress(OSError):
            self.storage.delete(self._key(kind, key))


# -- tool -------------------------------------------------------------------


class WebResearchTool:
    """Search + fetch facade used by the research agent."""

    def __init__(
        self,
        search_provider: SearchProvider | None = None,
        fetcher: PageFetcher | None = None,
        cache: SearchCache | None = None,
        *,
        max_concurrency: int = 3,
        user_agent: str = USER_AGENT,
    ) -> None:
        self.search_provider = search_provider or default_search_provider(user_agent=user_agent)
        self.fetcher = fetcher or HttpPageFetcher(user_agent=user_agent)
        self.cache = cache
        self.max_concurrency = max(1, max_concurrency)
        # URLs already reported as skipped; repeats (same URL from another query) log at DEBUG.
        self._skip_warned: set[str] = set()

    def _log_skip(self, url: str, error: Exception) -> None:
        key = _dedupe_key(url)
        if key in self._skip_warned:
            logger.debug("Skipping %s again: %s", url, error)
            return
        self._skip_warned.add(key)
        logger.warning("Skipping %s: %s", url, error)

    async def search(self, query: str, max_results: int = 10) -> list[SearchResult]:
        if self.cache is not None:
            hit = self.cache.get_search(query, max_results)
            if hit is not None:
                return hit
        results = await self.search_provider.search(query, max_results)
        if self.cache is not None and results:
            self.cache.set_search(query, max_results, results)
        return results

    async def fetch(self, url: str) -> PageContent:
        if self.cache is not None:
            hit = self.cache.get_page(url)
            if hit is not None:
                return hit
        page = await self.fetcher.fetch(url)
        if self.cache is not None:
            self.cache.set_page(url, page)
        return page

    async def fetch_many(self, urls: list[str]) -> list[PageContent | Exception]:
        """Fetch concurrently; each slot holds the page or the raised error."""
        sem = asyncio.Semaphore(self.max_concurrency)

        async def one(url: str) -> PageContent | Exception:
            async with sem:
                try:
                    return await self.fetch(url)
                except (ResearchError, httpx.HTTPError, ValueError) as exc:
                    return exc

        return list(await asyncio.gather(*(one(u) for u in urls)))

    async def search_and_fetch(self, query: str, max_results: int = 5) -> list[PageContent]:
        """Search, fetch the hits, skip failures, dedupe by final URL (rank order)."""
        results = await self.search(query, max_results)
        outcomes = await self.fetch_many([r.url for r in results])
        pages: list[PageContent] = []
        seen: set[str] = set()
        for result, outcome in zip(results, outcomes, strict=True):
            if isinstance(outcome, Exception):
                self._log_skip(result.url, outcome)
                continue
            key = _dedupe_key(outcome.final_url)
            if key in seen:
                continue
            seen.add(key)
            pages.append(outcome)
        return pages


# -- CLI --------------------------------------------------------------------


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ddi_ai.research.search",
        description=(
            "Search the web (Brave if BRAVE_SEARCH_API_KEY is set, else DuckDuckGo) "
            "and optionally fetch the pages."
        ),
    )
    parser.add_argument("query", help="Search query")
    parser.add_argument("--max", type=int, default=10, dest="max_results",
                        help="Maximum results (default 10)")
    parser.add_argument("--fetch", action="store_true", help="Fetch each result page")
    parser.add_argument("--json", action="store_true", help="Print JSON")
    parser.add_argument("--no-cache", action="store_true", help="Bypass the file cache")
    return parser


def _make_cache(no_cache: bool) -> SearchCache | None:
    if no_cache:
        return None
    try:
        from ddi_ai.storage.files import get_storage

        return FileSearchCache(get_storage())
    except Exception as exc:  # config/storage problems should not block a search
        print(f"warning: cache disabled ({exc})", file=sys.stderr)
        return None


async def _run_cli(args: argparse.Namespace) -> int:
    tool = WebResearchTool(cache=_make_cache(args.no_cache))
    print(f"provider: {provider_name(tool.search_provider)}", file=sys.stderr)
    try:
        results = await tool.search(args.query, max(1, args.max_results))
    except SearchError as exc:
        print(f"error: search failed: {exc}", file=sys.stderr)
        return 2
    if not results:
        print("No results.", file=sys.stderr)
        return 1

    outcomes: list[PageContent | Exception | None] = [None] * len(results)
    if args.fetch:
        outcomes = list(await tool.fetch_many([r.url for r in results]))

    if args.json:
        items = []
        for result, outcome in zip(results, outcomes, strict=True):
            item: dict = {"result": result.to_dict()}
            if isinstance(outcome, PageContent):
                item["citation"] = outcome.citation.to_dict()
                item["excerpt"] = outcome.text[:200]
            elif isinstance(outcome, Exception):
                item["error"] = str(outcome)
            items.append(item)
        print(json.dumps(items, indent=2, ensure_ascii=False))
        return 0

    for result, outcome in zip(results, outcomes, strict=True):
        print(f"{result.rank}. {result.title}\n   {result.url}")
        if isinstance(outcome, PageContent):
            published = outcome.published_at.date().isoformat() if outcome.published_at else "unknown"
            excerpt = " ".join(outcome.text[:200].split())
            print(f"   published: {published}")
            print(f"   {excerpt}")
        elif isinstance(outcome, Exception):
            print(f"   fetch failed: {outcome}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(errors="replace")
    try:
        return asyncio.run(_run_cli(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
