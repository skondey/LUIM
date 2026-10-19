"""Web research tools: search, page fetching, extraction, citations, caching.

Names from :mod:`ddi_ai.research.search` are loaded lazily so that
``python -m ddi_ai.research.search`` does not import the module twice
(which would trigger a runpy RuntimeWarning).
"""

from __future__ import annotations

import importlib
from typing import Any

from ddi_ai.research.extract import (
    extract_html,
    parse_ddg_html,
    parse_published_date,
    unwrap_ddg_url,
)
from ddi_ai.research.types import Citation, PageContent, SearchResult

_SEARCH_EXPORTS = frozenset(
    {
        "BraveSearch",
        "BrowserlessPageFetcher",
        "DuckDuckGoSearch",
        "FetchError",
        "FileSearchCache",
        "HttpPageFetcher",
        "InMemorySearchCache",
        "PageFetcher",
        "ResearchError",
        "SearchCache",
        "SearchError",
        "SearchProvider",
        "UnsafeURLError",
        "UnsupportedContentError",
        "WebResearchTool",
        "default_search_provider",
        "ensure_safe_url",
    }
)

__all__ = sorted(
    _SEARCH_EXPORTS
    | {
        "Citation",
        "PageContent",
        "SearchResult",
        "extract_html",
        "parse_ddg_html",
        "parse_published_date",
        "unwrap_ddg_url",
    }
)


def __getattr__(name: str) -> Any:
    if name in _SEARCH_EXPORTS:
        module = importlib.import_module("ddi_ai.research.search")
        return getattr(module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
