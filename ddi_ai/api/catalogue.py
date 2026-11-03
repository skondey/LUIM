"""Catalogue lookups for the Access_Gate resolvers (paid-access task 7.17; Req 7.4, 7.5, 7.10).

:class:`ConfigCatalogue` implements both
:class:`ddi_ai.api.routers.media.MediaCatalogue` and
:class:`ddi_ai.api.routers.access.AccessCatalogue` from the configured Plans
(``billing.plans``, loaded with :func:`ddi_ai.billing.plans.load_plans`):

* ``plan_ref(slug)`` - id of the per-course Plan for ``slug`` (402 bodies and
  ``/pricing?plan=`` redirects), else ``None``. The slug -> Plan choice is
  :func:`ddi_ai.billing.catalogue.course_plans`, the same one the public
  Catalogue lists prices from.
* ``course(slug)`` - every slug is a catalogue course that needs its own
  Entitlement, with that Plan ref.
* ``program_builder()`` - the Program_Builder scope; no Plan ref is known here.
* ``is_preview(slug, asset)`` - ``asset`` is one of the course's Preview_Lesson
  files given as ``previews`` (course-relative paths, from
  :func:`ddi_ai.billing.catalogue.preview_assets`). ``from_config`` knows no
  previews, because Preview_Lessons live in ``course_listings.preview_lessons``
  (read per request by :class:`ddi_ai.billing.catalogue.CatalogueService`);
  without them no file is opened without an Entitlement (fail closed).

``create_app`` stores one instance on ``app.state.catalogue`` and points the
media and access catalogue dependencies at it.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

from ddi_ai.access.gate import RequiredScope
from ddi_ai.access.model import Scope

logger = logging.getLogger(__name__)


class ConfigCatalogue:
    """Plan refs from configuration; Preview_Lesson files only when given (see module docstring)."""

    def __init__(
        self,
        course_plans: dict[str, str] | None = None,
        previews: Mapping[str, Iterable[str]] | None = None,
    ) -> None:
        self._course_plans = dict(course_plans or {})
        self._previews = {slug: frozenset(assets) for slug, assets in (previews or {}).items()}

    @classmethod
    def from_config(cls, config: Any) -> ConfigCatalogue:
        from ddi_ai.billing.catalogue import course_plans
        from ddi_ai.billing.plans import load_plans

        try:
            plans, _rejected = load_plans(config)
        except Exception as exc:  # noqa: BLE001 - a bad plan list must not stop the API; refusals stay 402
            logger.warning("billing.plans could not be loaded (%s); no Plan refs", type(exc).__name__)
            plans = []
        return cls({slug: plan.id for slug, plan in course_plans(plans).items()})

    # MediaCatalogue
    def is_preview(self, slug: str, asset: str) -> bool:
        return asset in self._previews.get(slug, frozenset())

    def plan_ref(self, slug: str) -> str | None:
        return self._course_plans.get(slug)

    # AccessCatalogue
    def course(self, slug: str) -> RequiredScope:
        return RequiredScope(Scope.course(slug), plan_ref=self.plan_ref(slug))

    def program_builder(self) -> RequiredScope:
        return RequiredScope(Scope.program_builder())


__all__ = ["ConfigCatalogue"]
