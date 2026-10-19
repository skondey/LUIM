"""Configuration loading.

``load_config`` / ``get_config`` / ``AppConfig`` live in ``ddi_ai.config.loader``
and ``ddi_ai.config.schema``; they are not imported here so that
``python -m ddi_ai.config.loader`` runs cleanly.
"""

from ddi_ai.config.settings import Settings, get_settings

__all__ = ["Settings", "get_settings"]
