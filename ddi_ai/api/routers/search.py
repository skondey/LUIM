"""Course search for the header Search_Box (luim task 5.7; design Parts D and E; Req 19).

``GET /api/search/courses?q=`` (:data:`~ddi_ai.api.policies.SIGNED_IN`) answers
``{query, mine: [...], catalogue: [...]}``:

* ``q`` is trimmed and cut to ``learning.search_max_query_chars`` code points (200 by default)
  before searching, so a longer query is searched by its first 200 characters and ``query``
  echoes what was searched (Req 19.3). An empty or whitespace-only query returns no results.
* A course matches when the NFC-normalised query is a case-insensitive contiguous substring of
  its title or subject (Req 19.2, :mod:`ddi_ai.learning.search`).
* ``mine`` holds matches from the caller's My learning list (card fields, ``progress``,
  ``saved``); ``catalogue`` holds published Catalogue matches the caller does not already have
  (public summary with Plan id and price, ``saved``). Each group is ordered by title ignoring
  case, each course appears once, and there are at most ``learning.search_max_results`` (50)
  in total (Req 19.1). Nothing else is searched, so no unpublished course and no other user's
  custom course is returned (Req 19.6).

The Learning_Service does the work (:meth:`ddi_ai.learning.service.LearningService.search_courses`);
without it (the test profile) the route answers ``503 learning_unavailable``. Responses are
``Cache-Control: no-store``.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from ddi_ai.access.gate import require
from ddi_ai.access.model import Subject
from ddi_ai.api.deps import get_config
from ddi_ai.api.policies import SIGNED_IN
from ddi_ai.api.routers.learning import NO_STORE, failure_response, get_learning_service
from ddi_ai.config.schema import AppConfig
from ddi_ai.learning.service import LearningService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/search", tags=["search"])

# The raw parameter may be longer than the search limit (it is cut, not refused, Req 19.3);
# this bound only keeps the input finite.
MAX_RAW_QUERY_CHARS = 8192
SEARCH_POLICY = SIGNED_IN


@router.get("/courses")
async def search_courses(
    q: Annotated[str, Query(max_length=MAX_RAW_QUERY_CHARS)] = "",
    subject: Subject = Depends(require(SEARCH_POLICY)),
    service: LearningService = Depends(get_learning_service),
    config: AppConfig = Depends(get_config),
) -> JSONResponse:
    """My learning matches first, then published Catalogue matches, at most 50 (Req 19.1-19.3, 19.6)."""
    try:
        result = await service.search_courses(
            subject,
            q,
            max_results=config.learning.search_max_results,
            max_query_chars=config.learning.search_max_query_chars,
        )
    except Exception as exc:  # noqa: BLE001 - every failure answers without a stack trace
        return failure_response(exc, "search")
    return JSONResponse(result, headers=dict(NO_STORE))


__all__ = ["MAX_RAW_QUERY_CHARS", "SEARCH_POLICY", "router", "search_courses"]
