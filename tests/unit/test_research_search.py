"""Unit tests for ddi_ai.research (no network, no DNS)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from ddi_ai.research import search as search_mod
from ddi_ai.research.extract import extract_html, parse_ddg_html, parse_published_date
from ddi_ai.config.loader import load_config
from ddi_ai.research.search import (
    BraveSearch,
    DuckDuckGoSearch,
    FetchError,
    SearchError,
    FileSearchCache,
    HttpPageFetcher,
    InMemorySearchCache,
    UnsafeURLError,
    UnsupportedContentError,
    WebResearchTool,
    default_search_provider,
)
from ddi_ai.research.types import Citation, PageContent, SearchResult
from ddi_ai.storage.files import LocalFileStorage

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "ddg_results.html"
PUBLIC_HOSTS = {
    "example.com": ["93.184.216.34"],
    "www.example.com": ["93.184.216.34"],
    "docs.example.org": ["93.184.216.35"],
    "evil.test": ["127.0.0.1"],
}


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(host: str, port: int) -> list[str]:
        if host in PUBLIC_HOSTS:
            return PUBLIC_HOSTS[host]
        raise OSError(f"unknown test host {host}")

    monkeypatch.setattr(search_mod, "resolve_host", resolve)


def mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def html_response(body: str, status: int = 200, **headers: str) -> httpx.Response:
    return httpx.Response(
        status, headers={"content-type": "text/html; charset=utf-8", **headers}, text=body
    )


def run(coro):
    return asyncio.run(coro)


def make_page(url: str = "https://www.docker.com/blog/post", **kw) -> PageContent:
    data = dict(
        url=url,
        final_url=url,
        title="Post",
        text="Body",
        fetched_at=datetime(2025, 1, 2, tzinfo=UTC),
    )
    data.update(kw)
    return PageContent(**data)


# -- DuckDuckGo parsing -----------------------------------------------------


def test_parse_ddg_fixture_skips_ads_and_unwraps_links() -> None:
    results = parse_ddg_html(FIXTURE.read_text(encoding="utf-8"))
    assert len(results) == 5
    assert [r.rank for r in results] == [1, 2, 3, 4, 5]
    assert results[0].title == "Get started | Docker Docs"
    assert results[0].url == "https://docs.docker.com/get-started/"
    assert results[0].snippet.startswith("This guide teaches you")
    assert results[2].url == "https://www.freecodecamp.org/news/the-docker-handbook/?utm=x"
    assert results[4].url == "https://www.youtube.com/watch?v=pTFZFxd4hOI"
    assert all("duckduckgo.com" not in r.url for r in results)
    assert all("Sponsored" not in r.title for r in results)


def test_parse_ddg_respects_max_results() -> None:
    assert len(parse_ddg_html(FIXTURE.read_text(encoding="utf-8"), max_results=2)) == 2


def test_duckduckgo_search_retries_once_on_5xx() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(503)
        return html_response(FIXTURE.read_text(encoding="utf-8"))

    async def go():
        async with mock_client(handler) as client:
            ddg = DuckDuckGoSearch(client, delay_seconds=0, retry_backoff=0)
            return await ddg.search("Docker   tutorial", max_results=10)

    results = run(go())
    assert len(results) == 5
    assert len(calls) == 2
    assert calls[1].url.host == "html.duckduckgo.com"
    assert b"q=Docker+tutorial" in calls[1].content


# -- extraction -------------------------------------------------------------


def test_extract_html_removes_boilerplate() -> None:
    html = """<html><head><title> My  Article </title>
    <style>.x{color:red}</style><script>var secret = 1;</script></head>
    <body><nav><a href="/">Home</a> Menu</nav><header>Site header</header>
    <main><h1>Heading</h1><p>First   paragraph&nbsp;text.</p><p>Second.</p></main>
    <aside>Related links</aside><footer>Copyright</footer>
    <noscript>Enable JS</noscript></body></html>"""
    page = extract_html(html)
    assert page.title == "My Article"
    assert page.text == "Heading\nFirst paragraph text.\nSecond."
    for junk in ("secret", "Menu", "Site header", "Related", "Copyright", "Enable JS", "color"):
        assert junk not in page.text


def test_extract_title_falls_back_to_og_title() -> None:
    page = extract_html('<meta property="og:title" content="OG Title"><p>x</p>')
    assert page.title == "OG Title"


def test_published_date_from_meta() -> None:
    html = '<head><meta property="article:published_time" content="2024-03-05T10:00:00Z"></head>'
    assert extract_html(html).published_at == datetime(2024, 3, 5, 10, tzinfo=UTC)


def test_published_date_from_json_ld_graph() -> None:
    html = """<script type="application/ld+json">
    [{"@context": "https://schema.org", "@graph": [
        {"@type": "WebSite", "name": "x"},
        {"@type": "Article", "datePublished": "2023-11-20T08:30:00+02:00"}]}]
    </script><p>Body</p>"""
    page = extract_html(html)
    assert page.published_at == datetime(2023, 11, 20, 6, 30, tzinfo=UTC)
    assert "datePublished" not in page.text


def test_published_date_absent_or_invalid_is_none() -> None:
    assert extract_html("<p>No date here</p>").published_at is None
    assert extract_html('<meta name="date" content="last tuesday">').published_at is None
    assert parse_published_date("2024-06-01") == datetime(2024, 6, 1, tzinfo=UTC)
    assert parse_published_date("") is None


# -- fetcher: SSRF, size, content type ----------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://10.0.0.5/",
        "http://169.254.169.254/latest/meta-data/",
        "http://localhost:8000/",
        "http://evil.test/",  # resolves to loopback
        "file:///etc/passwd",
    ],
)
def test_ssrf_guard_rejects_unsafe_urls(url: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("request should not be sent")

    async def go():
        async with mock_client(handler) as client:
            await HttpPageFetcher(client).fetch(url)

    with pytest.raises(UnsafeURLError):
        run(go())


def test_ssrf_guard_checks_redirect_hops() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://10.0.0.5/internal"})

    async def go():
        async with mock_client(handler) as client:
            await HttpPageFetcher(client).fetch("https://example.com/start")

    with pytest.raises(UnsafeURLError):
        run(go())
    assert seen == ["https://example.com/start"]


def test_fetch_follows_safe_redirect_and_extracts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        assert request.headers["user-agent"] == search_mod.USER_AGENT
        return html_response("<title>New</title><p>Hello</p>")

    async def go():
        async with mock_client(handler) as client:
            return await HttpPageFetcher(client).fetch("https://example.com/old")

    page = run(go())
    assert page.url == "https://example.com/old"
    assert page.final_url == "https://example.com/new"
    assert page.title == "New"
    assert page.text == "Hello"
    assert page.truncated is False


def test_size_cap_sets_truncated() -> None:
    body = "<title>Big</title>" + "<p>" + "a" * 5000 + "</p>"

    async def go():
        async with mock_client(lambda r: html_response(body)) as client:
            return await HttpPageFetcher(client, max_bytes=1000).fetch("https://example.com/")

    page = run(go())
    assert page.truncated is True
    assert len(page.text) < 1000


def test_non_html_content_type_rejected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "image/png"}, content=b"\x89PNG")

    async def go():
        async with mock_client(handler) as client:
            await HttpPageFetcher(client).fetch("https://example.com/file.png")

    with pytest.raises(UnsupportedContentError):
        run(go())


# -- caches -----------------------------------------------------------------


def test_in_memory_cache_hit_and_ttl_expiry() -> None:
    now = [datetime(2025, 1, 1, tzinfo=UTC)]
    cache = InMemorySearchCache(ttl_seconds=60, clock=lambda: now[0])
    results = [SearchResult(title="A", url="https://a.example/", rank=1)]
    cache.set_search("Docker  Tutorial", 5, results)
    assert cache.get_search("docker tutorial", 5) == results  # normalized key
    assert cache.get_search("docker tutorial", 10) is None
    page = make_page()
    cache.set_page(page.url, page)
    assert cache.get_page(page.url) == page

    now[0] += timedelta(seconds=61)
    assert cache.get_search("docker tutorial", 5) is None
    assert cache.get_page(page.url) is None


def test_file_search_cache_round_trip(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path)
    results = [SearchResult(title="A", url="https://a.example/", snippet="s", rank=1)]
    page = make_page(published_at=datetime(2024, 5, 1, tzinfo=UTC))
    writer = FileSearchCache(storage)
    writer.set_search("docker", 3, results)
    writer.set_page(page.url, page)

    reader = FileSearchCache(LocalFileStorage(tmp_path))
    assert reader.get_search("docker", 3) == results
    assert reader.get_page(page.url) == page
    keys = storage.list("research-cache")
    assert len(keys) == 2 and all(k.endswith(".json") for k in keys)


# -- tool -------------------------------------------------------------------


class StaticSearch:
    def __init__(self, urls: list[str]) -> None:
        self.urls = urls
        self.calls = 0

    async def search(self, query: str, max_results: int = 10) -> list[SearchResult]:
        self.calls += 1
        return [
            SearchResult(title=f"r{i}", url=u, rank=i)
            for i, u in enumerate(self.urls[:max_results], start=1)
        ]


def test_search_and_fetch_skips_failures_and_dedupes(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/a":
            return html_response("<title>A</title><p>alpha</p>")
        if path == "/broken":
            return httpx.Response(500)
        if path == "/alias":
            return httpx.Response(301, headers={"location": "https://example.com/a"})
        return html_response("<title>D</title><p>delta</p>")

    provider = StaticSearch(
        [
            "https://example.com/a",
            "https://example.com/broken",
            "https://example.com/alias",
            "https://docs.example.org/d",
        ]
    )

    async def go():
        async with mock_client(handler) as client:
            tool = WebResearchTool(provider, HttpPageFetcher(client), InMemorySearchCache())
            pages = await tool.search_and_fetch("anything", max_results=5)
            again = await tool.search("anything", 5)
            return pages, again

    with caplog.at_level("WARNING", logger="ddi_ai.research"):
        pages, again = run(go())
    assert [p.final_url for p in pages] == ["https://example.com/a", "https://docs.example.org/d"]
    assert "broken" in caplog.text
    assert provider.calls == 1  # second search served from cache
    assert len(again) == 4


def test_search_and_fetch_warns_once_per_skipped_url(caplog: pytest.LogCaptureFixture) -> None:
    provider = StaticSearch(["https://example.com/blocked"])

    async def go():
        async with mock_client(lambda r: httpx.Response(403)) as client:
            tool = WebResearchTool(provider, HttpPageFetcher(client))
            await tool.search_and_fetch("first query")
            await tool.search_and_fetch("second query")

    with caplog.at_level("DEBUG", logger="ddi_ai.research"):
        run(go())
    skips = [
        r
        for r in caplog.records
        if r.name == "ddi_ai.research" and r.getMessage().startswith("Skipping")
    ]
    assert [r.levelname for r in skips] == ["WARNING", "DEBUG"]


# -- user agent and Wikipedia -----------------------------------------------


def test_user_agent_is_descriptive_with_contact() -> None:
    ua = search_mod.research_user_agent("LUIM", "https://learn.example.com")
    assert ua.startswith("LUIM/0.1 (+https://learn.example.com; educational course research)")
    assert f"httpx/{httpx.__version__}" in ua
    assert "Mozilla" not in ua and "bot" not in ua.lower()
    assert search_mod.research_user_agent("My App", None).startswith("My-App/0.1 (educational course research)")


def test_fetch_user_agent_overridable() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["user-agent"])
        return html_response("<title>T</title><p>x</p>")

    async def go():
        async with mock_client(handler) as client:
            await HttpPageFetcher(client, user_agent="Custom/1.0 (+mailto:ops@example.com)").fetch(
                "https://example.com/"
            )

    run(go())
    assert seen == ["Custom/1.0 (+mailto:ops@example.com)"]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://en.wikipedia.org/wiki/Docker_(software)",
            "https://en.wikipedia.org/api/rest_v1/page/html/Docker_(software)",
        ),
        (
            "https://de.wikipedia.org/wiki/Kubernetes#Geschichte",
            "https://de.wikipedia.org/api/rest_v1/page/html/Kubernetes",
        ),
        (
            "https://en.wikipedia.org/wiki/AC/DC",
            "https://en.wikipedia.org/api/rest_v1/page/html/AC%2FDC",
        ),
        (
            "https://en.wikipedia.org/wiki/Star%20Wars:%20Episode%20IV",
            "https://en.wikipedia.org/api/rest_v1/page/html/Star_Wars%3A_Episode_IV",
        ),
        ("https://en.wikipedia.org/wiki/Special:Search", None),
        ("https://en.wikipedia.org/wiki/Category:Linux", None),
        ("https://en.wikipedia.org/w/index.php?title=Docker", None),
        ("https://en.wikipedia.org/wiki/Docker?action=edit", None),
        ("https://wikipedia.org.evil.test/wiki/Docker", None),
        ("https://example.com/wiki/Docker", None),
    ],
)
def test_wikipedia_rest_url(url: str, expected: str | None) -> None:
    assert search_mod.wikipedia_rest_url(url) == expected


def test_wikipedia_article_fetched_via_rest_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(PUBLIC_HOSTS, "en.wikipedia.org", ["185.15.59.224"])
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        assert request.headers["user-agent"] == search_mod.USER_AGENT
        return httpx.Response(
            200,
            headers={
                "content-type": 'text/html; charset=utf-8; profile="https://www.mediawiki.org/wiki/Specs/HTML/2.8.0"'
            },
            text="<html><head><title>Docker (software)</title></head>"
            "<body><p>Docker is a set of platform as a service products.</p></body></html>",
        )

    url = "https://en.wikipedia.org/wiki/Docker_(software)"

    async def go():
        async with mock_client(handler) as client:
            return await HttpPageFetcher(client).fetch(url)

    page = run(go())
    assert seen == ["https://en.wikipedia.org/api/rest_v1/page/html/Docker_(software)"]
    assert page.url == url
    assert page.final_url == url
    assert page.title == "Docker (software)"
    assert "platform as a service" in page.text


def test_fetch_error_raised_for_http_error_status() -> None:
    async def go():
        async with mock_client(lambda r: httpx.Response(404)) as client:
            await HttpPageFetcher(client).fetch("https://example.com/missing")

    with pytest.raises(FetchError):
        run(go())


# -- citations --------------------------------------------------------------


def test_citation_from_page() -> None:
    page = make_page(
        url="https://docker.com/x",
        final_url="https://www.docker.com/blog/post",
        title="Docker Blog",
        published_at=datetime(2024, 2, 1, tzinfo=UTC),
    )
    cite = Citation.from_page(page)
    assert cite.url == "https://www.docker.com/blog/post"
    assert cite.title == "Docker Blog"
    assert cite.publisher == "docker.com"
    assert cite.published_at == datetime(2024, 2, 1, tzinfo=UTC)
    assert cite.accessed_at == page.fetched_at
    assert page.citation == cite
    assert make_page(published_at=None).citation.published_at is None


# -- Brave Search -------------------------------------------------------------

BRAVE_KEY = "test-brave-key-123"
BRAVE_JSON = {
    "type": "search",
    "web": {
        "results": [
            {
                "title": "Get started | <strong>Docker</strong> Docs",
                "url": "https://docs.docker.com/get-started/",
                "description": "Learn <strong>Docker</strong> basics &amp; containers.",
            },
            {"title": "No URL", "description": "skipped"},
            {"title": "FTP", "url": "ftp://files.example.com/x", "description": "skipped"},
            {
                "title": "Docker docs again",
                "url": "https://docs.docker.com/get-started",  # duplicate (trailing slash)
                "description": "dup",
            },
            {
                "title": "The <strong>Docker</strong> Handbook",
                "url": "https://www.freecodecamp.org/news/the-docker-handbook/",
                "description": "A &quot;complete&quot; guide",
            },
        ]
    },
}


def test_brave_parses_results_and_sends_auth() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=BRAVE_JSON)

    async def go():
        async with mock_client(handler) as client:
            return await BraveSearch(BRAVE_KEY, client).search("Docker  tutorial", max_results=50)

    results = run(go())
    assert [r.rank for r in results] == [1, 2]
    assert results[0].title == "Get started | Docker Docs"
    assert results[0].snippet == "Learn Docker basics & containers."
    assert results[1].title == "The Docker Handbook"
    assert results[1].snippet == 'A "complete" guide'
    assert all(r.source == "brave" for r in results)

    request = calls[0]
    assert request.method == "GET"
    assert request.url.host == "api.search.brave.com"
    assert request.url.path == "/res/v1/web/search"
    assert request.url.params["q"] == "Docker tutorial"
    assert request.url.params["count"] == "20"  # capped
    assert request.headers["x-subscription-token"] == BRAVE_KEY
    assert request.headers["accept"] == "application/json"


def test_brave_401_raises_without_leaking_key() -> None:
    async def go():
        async with mock_client(lambda r: httpx.Response(401)) as client:
            await BraveSearch(BRAVE_KEY, client, retry_backoff=0).search("docker")

    with pytest.raises(SearchError) as info:
        run(go())
    assert "401" in str(info.value)
    assert BRAVE_KEY not in str(info.value)


def test_brave_retries_once_on_429() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(429) if len(calls) == 1 else httpx.Response(200, json=BRAVE_JSON)

    async def go():
        async with mock_client(handler) as client:
            return await BraveSearch(BRAVE_KEY, client, retry_backoff=0).search("docker", 1)

    results = run(go())
    assert len(calls) == 2
    assert len(results) == 1


def test_brave_repr_hides_key() -> None:
    text = repr(BraveSearch(BRAVE_KEY))
    assert BRAVE_KEY not in text
    assert "api_key='***'" in text


def test_duckduckgo_202_is_blocked_without_retry() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(202, text="challenge")

    async def go():
        async with mock_client(handler) as client:
            await DuckDuckGoSearch(client, delay_seconds=0, retry_backoff=0).search("docker")

    with pytest.raises(SearchError) as info:
        run(go())
    assert "BRAVE_SEARCH_API_KEY" in str(info.value)
    assert len(calls) == 1


def test_default_search_provider_picks_brave_when_key_configured() -> None:
    with_key = load_config("test", env={"BRAVE_SEARCH_API_KEY": BRAVE_KEY})
    without_key = load_config("test", env={})
    assert isinstance(default_search_provider(with_key), BraveSearch)
    assert isinstance(default_search_provider(without_key), DuckDuckGoSearch)


# -- markdown pages (docs.docker.com serves text/markdown) --------------------


def _fetch_markdown(body: str, url: str = "https://docs.example.org/get-started/") -> PageContent:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "text/markdown" in request.headers["accept"]
        return httpx.Response(
            200, headers={"content-type": "text/markdown; charset=utf-8"}, text=body
        )

    async def go():
        async with mock_client(handler) as client:
            return await HttpPageFetcher(client).fetch(url)

    return run(go())


def test_markdown_page_fetched_with_front_matter_title_and_date() -> None:
    body = (
        "---\n"
        "title: Get started\n"
        "description: Learn Docker\n"
        'date: "2024-05-01"\n'
        "---\n"
        "\n"
        "# Get started\n"
        "\n"
        "Install Docker first.\n"
        "\n"
        "```bash\n"
        "# not a heading\n"
        "docker run hello-world\n"
        "```\n"
    )
    page = _fetch_markdown(body)
    assert page.title == "Get started"
    assert page.text.startswith("# Get started")
    assert "title:" not in page.text and "description:" not in page.text
    assert "docker run hello-world" in page.text
    assert page.published_at == datetime(2024, 5, 1, tzinfo=UTC)


def test_markdown_title_from_front_matter_without_heading_and_no_date() -> None:
    page = _fetch_markdown("---\ntitle: Get started\n---\nSome text.\n```\n# comment\n```\n")
    assert page.title == "Get started"
    assert page.text.startswith("Some text.")
    assert page.published_at is None


def test_markdown_without_title_falls_back_to_url() -> None:
    page = _fetch_markdown("Plain markdown body.\n", url="https://docs.example.org/compose/")
    assert page.title == "compose"
    assert page.published_at is None


def test_zip_still_rejected_after_markdown_support() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "application/zip"}, content=b"PK")

    async def go():
        async with mock_client(handler) as client:
            await HttpPageFetcher(client).fetch("https://docs.example.org/guide.zip")

    with pytest.raises(UnsupportedContentError):
        run(go())


# -- PDF support ------------------------------------------------------------

SYLLABUS_LINES = ["Contract Law Syllabus"] + [
    f"Week {n}: formation, consideration, breach and remedies" for n in range(1, 9)
]


def _pdf_string(text: str) -> str:
    return "(" + text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"


def make_pdf(lines: list[str], info: dict[str, str] | None = None) -> bytes:
    """Hand-build a minimal one-page PDF (Helvetica text) with a correct xref table."""
    ops = ["BT", "/F1 12 Tf", "16 TL", "72 720 Td"]
    for i, line in enumerate(lines):
        if i:
            ops.append("T*")
        ops.append(f"{_pdf_string(line)} Tj")
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1") if lines else b""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    if info:
        entries = " ".join(f"/{k} {_pdf_string(v)}" for k, v in info.items())
        objects.append(f"<< {entries} >>".encode("latin-1"))
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    trailer = f"<< /Size {len(objects) + 1} /Root 1 0 R"
    if info:
        trailer += f" /Info {len(objects)} 0 R"
    out += f"trailer\n{trailer} >>\nstartxref\n{xref_at}\n%%EOF\n".encode()
    return bytes(out)


def _fetch_pdf(data: bytes, **fetcher_kw) -> PageContent:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "application/pdf" in request.headers["accept"]
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=data)

    async def go():
        async with mock_client(handler) as client:
            return await HttpPageFetcher(client, **fetcher_kw).fetch(
                "https://docs.example.org/syllabus.pdf"
            )

    return run(go())


def test_pdf_fetch_uses_metadata_title_and_creation_date() -> None:
    pytest.importorskip("pypdf")
    data = make_pdf(
        SYLLABUS_LINES,
        {"Title": "Contracts I Course Outline", "CreationDate": "D:20240115093000+05'30'"},
    )
    page = _fetch_pdf(data)
    assert page.title == "Contracts I Course Outline"
    assert page.published_at == datetime(2024, 1, 15, 4, 0, tzinfo=UTC)
    assert "consideration" in page.text and "Contract Law Syllabus" in page.text
    assert page.truncated is False


def test_pdf_filename_title_falls_back_to_first_line_and_bad_date_is_none() -> None:
    pytest.importorskip("pypdf")
    data = make_pdf(SYLLABUS_LINES, {"Title": "syllabus_final.doc", "CreationDate": "yesterday"})
    page = _fetch_pdf(data)
    assert page.title == "Contract Law Syllabus"
    assert page.published_at is None


def test_pdf_over_cap_is_skipped() -> None:
    pytest.importorskip("pypdf")
    data = make_pdf(SYLLABUS_LINES)
    with pytest.raises(FetchError, match="PDF larger than the cap"):
        _fetch_pdf(data, max_pdf_bytes=len(data) - 1)


def test_pdf_without_text_is_skipped() -> None:
    pytest.importorskip("pypdf")
    with pytest.raises(FetchError, match="no extractable text"):
        _fetch_pdf(make_pdf([]))


def test_non_pdf_bytes_with_pdf_content_type_is_fetch_error() -> None:
    pytest.importorskip("pypdf")
    with pytest.raises(FetchError, match="not a PDF"):
        _fetch_pdf(b"<html><body>Not really a PDF</body></html>")
    # Header present but no objects/xref: pypdf fails to parse -> clean FetchError.
    with pytest.raises(FetchError, match="Skipped PDF"):
        _fetch_pdf(b"%PDF-1.4\ngarbage without objects or xref")


def test_parse_pdf_date_variants() -> None:
    from ddi_ai.research.extract import parse_pdf_date

    assert parse_pdf_date("D:20240115093000+05'30'") == datetime(2024, 1, 15, 4, 0, tzinfo=UTC)
    assert parse_pdf_date("D:20240115093000Z") == datetime(2024, 1, 15, 9, 30, tzinfo=UTC)
    assert parse_pdf_date("D:20240115") == datetime(2024, 1, 15, tzinfo=UTC)
    assert parse_pdf_date("D:20241345") is None  # month 13
    assert parse_pdf_date("D:2024") is None  # date part required
    assert parse_pdf_date(None) is None


# -- TLS: OS certificate store -----------------------------------------------


def test_ssl_context_is_ssl_context() -> None:
    import ssl

    pytest.importorskip("truststore")
    search_mod._ssl_context.cache_clear()
    assert isinstance(search_mod._ssl_context(), ssl.SSLContext)


def test_owned_client_gets_verify_injected_client_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict] = []

    class FakeClient:
        def __init__(self, **kwargs) -> None:
            captured.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc) -> None:
            return None

    real = mock_client(lambda r: httpx.Response(200))
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)

    async def go():
        async with search_mod._client_scope(None, 5.0) as owned:
            assert isinstance(owned, FakeClient)
        async with search_mod._client_scope(real, 5.0) as injected:
            assert injected is real

    run(go())
    assert len(captured) == 1
    verify = captured[0]["verify"]
    assert verify is True or verify is search_mod._ssl_context()
    assert verify is not False
