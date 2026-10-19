"""Data types shared by the research tools (search results, pages, citations)."""

from __future__ import annotations

from urllib.parse import urlsplit

from pydantic import AwareDatetime, Field

from ddi_ai.models.base import DomainModel


def publisher_from_url(url: str) -> str | None:
    """Hostname without a leading ``www.``, or None if the URL has no host."""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    if not host:
        return None
    host = host.lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host or None


class SearchResult(DomainModel):
    """One organic result returned by a search provider."""

    title: str
    url: str
    snippet: str = ""
    source: str = "duckduckgo"
    rank: int = Field(ge=1)


class Citation(DomainModel):
    """Attribution for a fetched source.

    ``published_at`` is only set when the page states a publish date; it is
    never guessed. ``accessed_at`` is when we fetched the page.
    """

    title: str
    url: str
    published_at: AwareDatetime | None = None
    accessed_at: AwareDatetime
    publisher: str | None = None

    @classmethod
    def from_page(cls, page: PageContent) -> Citation:
        url = page.final_url or page.url
        return cls(
            title=page.title.strip() or url,
            url=url,
            published_at=page.published_at,
            accessed_at=page.fetched_at,
            publisher=publisher_from_url(url),
        )


class PageContent(DomainModel):
    """Cleaned text of a fetched web page."""

    url: str
    final_url: str
    title: str
    text: str
    published_at: AwareDatetime | None = None
    fetched_at: AwareDatetime
    rendered: bool = False
    truncated: bool = False

    @property
    def citation(self) -> Citation:
        return Citation.from_page(self)
