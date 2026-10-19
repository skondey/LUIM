"""Parsing helpers: page text/title/publish-date extraction (HTML, Markdown,
plain text, PDF) and DuckDuckGo results-page parsing. HTML uses stdlib
``html.parser``; PDF uses ``pypdf`` (imported lazily)."""

from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ddi_ai.research.types import SearchResult

MAX_TEXT_CHARS = 100_000

# Elements whose content is boilerplate or not human-readable text.
SKIP_TAGS = frozenset(
    {"script", "style", "noscript", "nav", "header", "footer", "aside", "form",
     "svg", "template", "iframe"}
)
# Elements that start a new line in the extracted text.
BLOCK_TAGS = frozenset(
    {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
     "tr", "table", "section", "article", "main", "blockquote", "pre", "dd",
     "dt", "dl", "hr", "figcaption", "summary", "details"}
)
# Meta keys (property/name/itemprop, lowercased) in priority order.
META_DATE_KEYS = ("article:published_time", "og:published_time", "datepublished", "date")

_INLINE_WS = re.compile(r"[^\S\n]+")


def clean_text(raw: str) -> str:
    """Collapse runs of whitespace within lines and drop blank lines."""
    lines = (_INLINE_WS.sub(" ", line).strip() for line in raw.split("\n"))
    return "\n".join(line for line in lines if line)


def parse_published_date(value: Any) -> datetime | None:
    """Parse an ISO 8601 date/datetime into an aware UTC datetime.

    Handles a trailing ``Z`` and date-only values. Naive values are taken as
    UTC. Returns None for anything unparseable; never guesses.
    """
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s:
        return None
    if s[-1] in "Zz":
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _find_json_ld_date(obj: Any, depth: int = 0) -> str | None:
    """Depth-limited search for ``datePublished`` (handles lists and @graph)."""
    if depth > 6:
        return None
    if isinstance(obj, list):
        for item in obj:
            found = _find_json_ld_date(item, depth + 1)
            if found:
                return found
        return None
    if isinstance(obj, dict):
        value = obj.get("datePublished")
        if isinstance(value, str) and value.strip():
            return value
        graph = obj.get("@graph")
        if graph is not None:
            found = _find_json_ld_date(graph, depth + 1)
            if found:
                return found
        for key, child in obj.items():
            if key != "@graph" and isinstance(child, (dict, list)):
                found = _find_json_ld_date(child, depth + 1)
                if found:
                    return found
    return None


@dataclass
class ExtractedPage:
    title: str
    text: str
    published_at: datetime | None
    text_truncated: bool = False


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_stack: list[str] = []
        self.text_parts: list[str] = []
        self.title_parts: list[str] = []
        self.in_title = False
        self.title_done = False
        self.og_title: str | None = None
        self.meta_dates: list[tuple[int, str]] = []
        self.time_dates: list[str] = []
        self.ld_blocks: list[str] = []
        self._ld_buf: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            self._handle_meta(a)
            return
        itemprop = a.get("itemprop", "").lower()
        if itemprop == "datepublished":
            value = a.get("content") or a.get("datetime")
            if value:
                self.meta_dates.append((META_DATE_KEYS.index("datepublished"), value))
        if tag == "time" and a.get("datetime"):
            self.time_dates.append(a["datetime"])
        if tag == "script" and a.get("type", "").strip().lower() == "application/ld+json":
            self._ld_buf = []
        if tag in SKIP_TAGS:
            self.skip_stack.append(tag)
            return
        if tag == "title" and not self.skip_stack and not self.title_done:
            self.in_title = True
            return
        if tag in BLOCK_TAGS and not self.skip_stack:
            self.text_parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # Self-closing tags (<br/>, <meta/>, <svg/>) never open a region.
        if tag in SKIP_TAGS:
            return
        self.handle_starttag(tag, attrs)

    def _handle_meta(self, a: dict[str, str]) -> None:
        content = a.get("content", "").strip()
        if not content:
            return
        for attr in ("property", "name", "itemprop"):
            key = a.get(attr, "").strip().lower()
            if not key:
                continue
            if key == "og:title" and self.og_title is None:
                self.og_title = content
            if key in META_DATE_KEYS:
                self.meta_dates.append((META_DATE_KEYS.index(key), content))

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._ld_buf is not None:
            self.ld_blocks.append("".join(self._ld_buf))
            self._ld_buf = None
        if tag in self.skip_stack:
            # Pop up to and including the most recent matching open tag.
            idx = len(self.skip_stack) - 1 - self.skip_stack[::-1].index(tag)
            del self.skip_stack[idx:]
            return
        if tag == "title" and self.in_title:
            self.in_title = False
            self.title_done = True
            return
        if tag in BLOCK_TAGS and not self.skip_stack:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._ld_buf is not None:
            self._ld_buf.append(data)
            return
        if self.skip_stack:
            return
        if self.in_title:
            self.title_parts.append(data)
            return
        self.text_parts.append(data)

    # -- results -----------------------------------------------------------

    def published_at(self) -> datetime | None:
        for _, value in sorted(self.meta_dates, key=lambda item: item[0]):
            dt = parse_published_date(value)
            if dt:
                return dt
        for block in self.ld_blocks:
            try:
                data = json.loads(block.strip())
            except (ValueError, TypeError):
                continue
            dt = parse_published_date(_find_json_ld_date(data))
            if dt:
                return dt
        for value in self.time_dates:
            dt = parse_published_date(value)
            if dt:
                return dt
        return None


def extract_html(html: str, *, max_chars: int = MAX_TEXT_CHARS) -> ExtractedPage:
    """Extract title, cleaned body text and publish date from an HTML document."""
    parser = _PageParser()
    parser.feed(html)
    parser.close()
    title = " ".join("".join(parser.title_parts).split())
    if not title and parser.og_title:
        title = " ".join(parser.og_title.split())
    text = clean_text("".join(parser.text_parts))
    truncated = len(text) > max_chars
    if truncated:
        text = text[:max_chars]
    return ExtractedPage(
        title=title, text=text, published_at=parser.published_at(), text_truncated=truncated
    )


def extract_plain_text(text: str, *, max_chars: int = MAX_TEXT_CHARS) -> ExtractedPage:
    cleaned = clean_text(text)
    truncated = len(cleaned) > max_chars
    return ExtractedPage(
        title="", text=cleaned[:max_chars], published_at=None, text_truncated=truncated
    )


# -- Markdown (e.g. docs.docker.com serves text/markdown) --------------------

# A leading ``---`` ... ``---`` block (YAML-ish front matter).
_FRONT_MATTER_RE = re.compile(
    r"\A\ufeff?[ \t]*---[ \t]*\r?\n(.*?)(?:\r?\n)?^---[ \t]*(?:\r?\n|\Z)",
    re.DOTALL | re.MULTILINE,
)
_FM_LINE_RE = re.compile(r"^([A-Za-z_][\w-]*)[ \t]*:[ \t]*(.*?)[ \t]*$")
_H1_RE = re.compile(r"^ {0,3}#[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_BLANK_RUN_RE = re.compile(r"\n{3,}")
FRONT_MATTER_DATE_KEYS = ("published", "date")


def _parse_front_matter(block: str) -> dict[str, str]:
    """Top-level ``key: value`` pairs only; nested/list values are ignored."""
    out: dict[str, str] = {}
    for line in block.splitlines():
        m = _FM_LINE_RE.match(line)
        if not m:
            continue
        value = m.group(2)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out.setdefault(m.group(1).lower(), value.strip())
    return out


def _first_h1(text: str) -> str:
    """First ``# Title`` heading outside fenced code blocks (shell comments look alike)."""
    fence: str | None = None
    for line in text.splitlines():
        m = _FENCE_RE.match(line)
        if m:
            marker = m.group(1)
            if fence is None:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = None
            continue
        if fence is not None:
            continue
        h = _H1_RE.match(line)
        if h:
            return " ".join(h.group(1).split())
    return ""


def extract_markdown(text: str, *, max_chars: int = MAX_TEXT_CHARS) -> ExtractedPage:
    """Extract title, text and publish date from a Markdown document.

    Title: first ATX ``# Heading``, else front-matter ``title:``, else empty
    (callers fall back to the URL). A leading front-matter block is removed;
    the Markdown itself is kept. The date comes only from front-matter
    ``published:`` / ``date:``; otherwise None.
    """
    meta: dict[str, str] = {}
    m = _FRONT_MATTER_RE.match(text)
    if m:
        meta = _parse_front_matter(m.group(1))
        text = text[m.end():]
    body = "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").split("\n"))
    body = _BLANK_RUN_RE.sub("\n\n", body).strip()
    title = _first_h1(body) or " ".join(meta.get("title", "").split())
    published_at = None
    for key in FRONT_MATTER_DATE_KEYS:
        published_at = parse_published_date(meta.get(key))
        if published_at:
            break
    truncated = len(body) > max_chars
    return ExtractedPage(
        title=title, text=body[:max_chars], published_at=published_at, text_truncated=truncated
    )


# -- PDF (syllabi, course outlines) -----------------------------------------

PDF_MIN_TEXT_CHARS = 200
PDF_MAX_PAGES = 60
_PDF_TITLE_MAX = 120
# D:YYYYMMDDHHmmSS followed by Z, or +HH'mm' / -HH'mm' (apostrophes optional).
_PDF_DATE_RE = re.compile(
    r"^(?:D:)?(\d{4})(\d{2})(\d{2})(\d{2})?(\d{2})?(\d{2})?"
    r"(?:([Zz])|([+\-])(\d{2})'?(?:(\d{2})'?)?)?\s*$"
)
# Titles that are really file names or producer junk.
_FILENAME_TITLE_RE = re.compile(
    r"\.(?:pdf|docx?|pptx?|xlsx?|rtf|txt|odt|indd|tex|dvi|ps)\s*$", re.IGNORECASE
)
_JUNK_TITLES = frozenset({"untitled", "untitled document", "title", "document", "slide 1"})


def parse_pdf_date(value: Any) -> datetime | None:
    """Parse a PDF date string (``D:YYYYMMDDHHmmSS+HH'mm'``) to aware UTC.

    Year, month and day are required; time and offset are optional (a missing
    offset is taken as UTC). Returns None for anything else; never guesses.
    """
    if value is None:
        return None
    m = _PDF_DATE_RE.match(str(value).strip())
    if not m:
        return None
    year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    hour, minute, second = (int(g) if g else 0 for g in m.group(4, 5, 6))
    offset = timedelta(0)
    if m.group(8):
        off = timedelta(hours=int(m.group(9)), minutes=int(m.group(10) or 0))
        offset = off if m.group(8) == "+" else -off
    try:
        dt = datetime(year, month, day, hour, minute, second, tzinfo=timezone(offset))
    except ValueError:
        return None
    return dt.astimezone(UTC)


def _usable_pdf_title(value: Any) -> str:
    if value is None:
        return ""
    title = " ".join(str(value).split())
    if len(title) < 3 or not any(ch.isalpha() for ch in title):
        return ""
    if _FILENAME_TITLE_RE.search(title) or title.lower() in _JUNK_TITLES:
        return ""
    return title


def extract_pdf(
    data: bytes, *, max_chars: int = MAX_TEXT_CHARS, max_pages: int = PDF_MAX_PAGES
) -> ExtractedPage:
    """Extract title, text and creation date from PDF bytes (CPU-bound; run in a thread).

    Raises ValueError when pypdf is missing, the bytes are not a readable PDF,
    the PDF is encrypted with a password, or it has no extractable text
    (scanned/image-only; no OCR is attempted).
    """
    try:
        import pypdf
    except ImportError as exc:
        raise ValueError("PDF support needs pypdf; install pypdf (see requirements.txt)") from exc
    if b"%PDF-" not in data[:1024]:
        raise ValueError("Response is not a PDF (missing %PDF header)")
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                decrypted = reader.decrypt("")
            except Exception as exc:  # e.g. AES without the crypto extra
                raise ValueError(f"PDF is encrypted; skipped ({type(exc).__name__})") from exc
            if not decrypted:
                raise ValueError("PDF is password-protected; skipped")
        page_count = len(reader.pages)
    except ValueError:
        raise
    except Exception as exc:  # pypdf raises a variety of errors on broken files
        raise ValueError(f"Not a readable PDF ({type(exc).__name__}: {exc})") from exc

    truncated = page_count > max_pages
    parts: list[str] = []
    total = 0
    for index in range(min(page_count, max_pages)):
        try:
            page_text = reader.pages[index].extract_text() or ""
        except Exception:  # one bad page should not sink the document
            continue
        parts.append(page_text)
        total += len(page_text)
        if total > max_chars * 2:  # plenty of raw text; stop parsing early
            truncated = truncated or index + 1 < page_count
            break
    text = clean_text("\n".join(parts))
    if len(text) < PDF_MIN_TEXT_CHARS:
        raise ValueError("PDF has no extractable text (probably scanned)")
    if len(text) > max_chars:
        text = text[:max_chars]
        truncated = True

    title = ""
    published_at = None
    try:
        meta = reader.metadata
    except Exception:
        meta = None
    if meta is not None:
        title = _usable_pdf_title(meta.get("/Title"))
        published_at = parse_pdf_date(meta.get("/CreationDate"))
    if not title:
        first = next((line for line in text.split("\n") if line.strip()), "")
        if len(first) <= _PDF_TITLE_MAX:
            title = first
    return ExtractedPage(
        title=title, text=text, published_at=published_at, text_truncated=truncated
    )


# -- DuckDuckGo results page ------------------------------------------------


def unwrap_ddg_url(href: str) -> str | None:
    """Turn a DuckDuckGo redirect link into the target URL.

    Returns None for ad links (``/y.js``) and non-http(s) targets.
    """
    href = (href or "").strip()
    if not href:
        return None
    if href.startswith("//"):
        href = "https:" + href
    elif href.startswith("/"):
        href = "https://duckduckgo.com" + href
    try:
        parts = urlsplit(href)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host == "duckduckgo.com" or host.endswith(".duckduckgo.com"):
        if parts.path.startswith("/y.js"):
            return None  # ad click-through
        if parts.path.startswith("/l/"):
            target = parse_qs(parts.query).get("uddg", [None])[0]
            if not target:
                return None
            href = target
            try:
                parts = urlsplit(href)
            except ValueError:
                return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return href


@dataclass
class _RawResult:
    href: str
    is_ad: bool
    title_parts: list[str]
    snippet_parts: list[str]


class _DDGParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[_RawResult] = []
        self._container_is_ad = False
        self._capture: str | None = None  # "title" | "snippet"
        self._capture_tag = ""
        self._capture_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        classes = a.get("class", "").split()
        if self._capture is not None:
            if tag == self._capture_tag:
                self._capture_depth += 1
            return
        if tag == "div" and "result" in classes:
            self._container_is_ad = "result--ad" in classes
            return
        if "badge--ad" in classes and self.results:
            self.results[-1].is_ad = True
        if tag == "a" and "result__a" in classes:
            self.results.append(_RawResult(a.get("href", ""), self._container_is_ad, [], []))
            self._start_capture("title", tag)
        elif "result__snippet" in classes and self.results:
            self._start_capture("snippet", tag)

    def _start_capture(self, kind: str, tag: str) -> None:
        self._capture = kind
        self._capture_tag = tag
        self._capture_depth = 1

    def handle_endtag(self, tag: str) -> None:
        if self._capture is not None and tag == self._capture_tag:
            self._capture_depth -= 1
            if self._capture_depth <= 0:
                self._capture = None

    def handle_data(self, data: str) -> None:
        if self._capture == "title":
            self.results[-1].title_parts.append(data)
        elif self._capture == "snippet":
            self.results[-1].snippet_parts.append(data)


def parse_ddg_html(html: str, max_results: int = 10) -> list[SearchResult]:
    """Parse DuckDuckGo's HTML results page into ranked organic results."""
    parser = _DDGParser()
    parser.feed(html)
    parser.close()
    out: list[SearchResult] = []
    seen: set[str] = set()
    for raw in parser.results:
        if raw.is_ad:
            continue
        url = unwrap_ddg_url(raw.href)
        if not url or url in seen:
            continue
        title = " ".join("".join(raw.title_parts).split())
        if not title:
            continue
        seen.add(url)
        snippet = " ".join("".join(raw.snippet_parts).split())
        out.append(SearchResult(title=title, url=url, snippet=snippet, rank=len(out) + 1))
        if len(out) >= max_results:
            break
    return out
