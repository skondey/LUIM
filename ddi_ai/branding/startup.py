"""Branding startup checks shared by the API and the Celery workers (design Part A "Startup").

:func:`check_branding_startup` loads the configured Default_Branding
(:func:`ddi_ai.branding.defaults.load_configured_default_branding`: the file, every referenced
image including the Logo, field and Contrast_Check validation) and checks that every
Allowed_Font_List family that is not a system font has its self-hosted font file
(:func:`ddi_ai.branding.fonts.check_configured_fonts`, Req 31.9).

Both checks are file-only, so ``create_app()`` stays offline. Any failure is logged with the
file path, the first failing field and the reason, and re-raised, so the entry points exit
non-zero (Req 3.5, 31.9). ``create_app()`` calls this before it builds routes; the Celery
worker calls it at ``worker_init`` (:func:`ddi_ai.workers.branding.check_branding_at_worker_start`).
"""

from __future__ import annotations

import logging
from typing import Any

from ddi_ai.branding.defaults import DefaultBranding, DefaultBrandingError, load_configured_default_branding
from ddi_ai.branding.fonts import FontManifestError, MissingFontError, check_configured_fonts

logger = logging.getLogger(__name__)

# Every exception check_branding_startup raises for a failed check.
STARTUP_ERRORS: tuple[type[Exception], ...] = (DefaultBrandingError, FontManifestError, MissingFontError)


def check_branding_startup(config: Any) -> DefaultBranding:
    """Load the Default_Branding and check the Allowed_Font_List; return the loaded defaults.

    ``config`` is an ``AppConfig`` (or anything with a ``branding`` section). Raises
    :class:`~ddi_ai.branding.defaults.DefaultBrandingError`,
    :class:`~ddi_ai.branding.fonts.FontManifestError` or
    :class:`~ddi_ai.branding.fonts.MissingFontError` after logging it.
    """
    try:
        default = load_configured_default_branding(config)
    except DefaultBrandingError as exc:
        # e.g. "Default_Branding invalid: design/luim/assets/logo.png (field logo): file not found"
        logger.error("%s", exc)
        raise
    try:
        check_configured_fonts(config)
    except FontManifestError as exc:
        logger.error("%s", exc)
        raise
    except MissingFontError as exc:  # each family is also logged by check_allowed_fonts
        logger.error("%s", exc)
        raise
    return default


__all__ = ["STARTUP_ERRORS", "check_branding_startup"]
