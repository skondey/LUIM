"""Org-resolved product names for backend messages (luim task 10.5; Req 1.7, 4.6, 4.7, 18.4).

Mail senders and the Assistant take the Product_Name at send time, so an Org change shows in
the next message. Both use the Org value (Org_Branding, else Default_Branding through
:meth:`~ddi_ai.branding.service.BrandingService.org_names`), never a User_Branding_Override.

The helpers only wrap :meth:`BrandingService.org_names`. They import nothing at module load, so
mail and privacy modules can use them without importing the branding package.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.branding.service import BrandingService

__all__ = ["ProductNameSource", "org_product_name", "worker_product_name"]

# Async callable returning the Org-resolved Product_Name (a str).
ProductNameSource = Callable[[], Awaitable[str]]


def org_product_name(get_service: Callable[[], BrandingService]) -> ProductNameSource:
    """Product_Name source over the branding service returned by ``get_service``.

    ``get_service`` is called on each lookup, so a service that starts after the mail or
    privacy service was built (``app.state.branding_service``) is still found.
    """

    async def product_name() -> str:
        return (await get_service().org_names()).product_name

    return product_name


def worker_product_name(config: Any, sessionmaker: Callable[[], Any]) -> ProductNameSource:
    """Product_Name source for a worker process that has its own sessionmaker and no API state.

    Reads the Org_Branding row with ``sessionmaker`` (the worker's NullPool maker). The
    Default_Branding is loaded from ``config`` when the service is built.
    """
    from ddi_ai.branding.service import BrandingService
    from ddi_ai.branding.store import SqlBrandingStore
    from ddi_ai.security.audit import AuditLog

    service = BrandingService.from_config(config, SqlBrandingStore(sessionmaker, audit_log=AuditLog()))
    return org_product_name(lambda: service)
