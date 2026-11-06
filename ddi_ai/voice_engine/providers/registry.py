"""Provider registry: look up voice adapters by name (Req 9.1).

A registry maps a provider name to a *factory* (a class or any callable
returning a :class:`VoiceProvider`). :meth:`VoiceProviderRegistry.get` builds
a new instance, passing keyword arguments through to the factory.

The module-level :data:`default_registry` has ``fake`` and ``elevenlabs``
registered. The ElevenLabs factory accepts ``config=AppConfig`` (reads the
key from ``config.secrets``) or the constructor keywords directly.
"""

from __future__ import annotations

import importlib.util
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ddi_ai.voice_engine.errors import ProviderNotFoundError
from ddi_ai.voice_engine.providers.base import VoiceProvider
from ddi_ai.voice_engine.providers.fake import FakeVoiceProvider

ProviderFactory = Callable[..., VoiceProvider]

logger = logging.getLogger(__name__)

# Repo root (same anchor as ddi_ai.brand.kit.REPO_ROOT); relative config paths resolve from here.
REPO_ROOT = Path(__file__).resolve().parents[3]

_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")


def _normalize(name: str) -> str:
    key = (name or "").strip().lower()
    if not _NAME.match(key):
        raise ValueError(f"invalid provider name {name!r}: use lowercase letters, digits, '-' or '_'")
    return key


class VoiceProviderRegistry:
    def __init__(self) -> None:
        self._factories: dict[str, ProviderFactory] = {}

    def register(self, name: str, factory: ProviderFactory, *, replace: bool = False) -> None:
        """Register ``factory`` under ``name``. Re-registering needs ``replace=True``."""
        key = _normalize(name)
        if not callable(factory):
            raise TypeError("provider factory must be callable")
        if key in self._factories and not replace:
            raise ValueError(f"voice provider {key!r} is already registered")
        self._factories[key] = factory

    def unregister(self, name: str) -> None:
        self._factories.pop(_normalize(name), None)

    def get(self, name: str, **kwargs: Any) -> VoiceProvider:
        """Build a new provider instance. Unknown name -> :class:`ProviderNotFoundError`."""
        key = _normalize(name)
        try:
            factory = self._factories[key]
        except KeyError:
            raise ProviderNotFoundError(
                f"no voice provider registered as {key!r}; available: {self.names()}"
            ) from None
        provider = factory(**kwargs)
        if not isinstance(provider, VoiceProvider):
            raise TypeError(f"factory for {key!r} returned {type(provider).__name__}, not a VoiceProvider")
        return provider

    def names(self) -> list[str]:
        return sorted(self._factories)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name.strip().lower() in self._factories


def _elevenlabs_factory(**kwargs: Any) -> VoiceProvider:
    # Imported lazily so the registry (and the fake provider) load without httpx setup.
    from ddi_ai.voice_engine.providers.elevenlabs import ElevenLabsProvider

    config = kwargs.pop("config", None)
    if config is not None:
        return ElevenLabsProvider.from_config(config, **kwargs)
    return ElevenLabsProvider(**kwargs)


def _xtts_factory(**kwargs: Any) -> VoiceProvider:
    # Self-hosted XTTS-v2 server (task 31.3); lazy import like ElevenLabs.
    from ddi_ai.voice_engine.providers.xtts import XTTSProvider

    config = kwargs.pop("config", None)
    if config is not None:
        return XTTSProvider.from_config(config, **kwargs)
    return XTTSProvider(**kwargs)


PIPER_MISSING_WARNING = "Piper not installed (pip install -r requirements-voice.txt); using the offline test tone"


def piper_available() -> bool:
    """True when the ``piper`` package (piper-tts) is importable."""
    try:
        return importlib.util.find_spec("piper") is not None
    except (ImportError, ValueError):
        return False


def _piper_factory(**kwargs: Any) -> VoiceProvider:
    # Free offline TTS. Without piper-tts installed, fall back to the fake provider so runs don't fail.
    config = kwargs.pop("config", None)
    if not piper_available():
        logger.warning(PIPER_MISSING_WARNING)
        return FakeVoiceProvider()
    from ddi_ai.voice_engine.providers.piper import PiperVoiceProvider

    if config is not None:
        section = config.voice.piper
        model_dir = Path(section.model_dir)
        if not model_dir.is_absolute():
            model_dir = REPO_ROOT / model_dir
        kwargs = {
            "voice": section.voice,
            "model_dir": model_dir,
            "length_scale": section.length_scale,
            "sentence_silence": section.sentence_silence,
            **kwargs,
        }
    return PiperVoiceProvider(**kwargs)


default_registry = VoiceProviderRegistry()
default_registry.register("fake", FakeVoiceProvider)
default_registry.register("elevenlabs", _elevenlabs_factory)
default_registry.register("xtts", _xtts_factory)
default_registry.register("piper", _piper_factory)


def provider_from_config(config: Any, *, registry: VoiceProviderRegistry | None = None) -> VoiceProvider:
    """Build the provider named by ``config.voice.engine`` (``engine_provider`` or ``default_provider``).

    Real adapters get ``config=`` (they read their keys from ``config.secrets``);
    the fake provider takes no arguments.
    """
    registry = registry or default_registry
    name = config.voice.engine
    if _normalize(name) == "fake":
        return registry.get(name)
    return registry.get(name, config=config)


# Providers a voice profile stays bound to whatever ``voice.engine`` says: the profile's voice lives in
# that provider's account (e.g. a voice the author cloned on ElevenLabs and linked to the profile).
PROFILE_BOUND_PROVIDERS: frozenset[str] = frozenset({"elevenlabs"})


def narration_provider_name(config: Any, profile: Any) -> str:
    """Provider that narrates in ``profile``.

    A profile stored with ``provider="elevenlabs"`` and a real (non ``fake-``) provider
    voice id narrates through ElevenLabs even when ``voice.engine`` is ``fake`` (dev):
    the voice exists only there. Every other profile uses ``voice.engine`` as before,
    so fake-backed profiles stay fake (and are refused outside tests).
    """
    stored = str(getattr(profile, "provider", "") or "").strip().lower()
    voice_id = str(getattr(profile, "provider_voice_id", "") or "")
    if stored in PROFILE_BOUND_PROVIDERS and voice_id and not voice_id.startswith("fake-"):
        return stored
    return _normalize(config.voice.engine)


def narration_provider_from_config(
    config: Any, profile: Any, *, registry: VoiceProviderRegistry | None = None
) -> VoiceProvider:
    """Build the provider for narrating in ``profile`` (see :func:`narration_provider_name`).

    A missing API key raises :class:`~ddi_ai.voice_engine.errors.VoiceProviderConfigError`.
    """
    registry = registry or default_registry
    name = narration_provider_name(config, profile)
    if name == _normalize(config.voice.engine):
        return provider_from_config(config, registry=registry)
    return registry.get(name, config=config)


def stock_provider_from_config(config: Any, *, registry: VoiceProviderRegistry | None = None) -> VoiceProvider:
    """Provider for stock-voice narration (``voice.stock_voice.provider``).

    With ``voice.engine`` = ``fake`` (dev/test profiles) the offline fake provider is
    used so local runs never call a paid API. A missing API key raises
    :class:`~ddi_ai.voice_engine.errors.VoiceProviderConfigError` naming the env var.
    """
    registry = registry or default_registry
    name = config.voice.stock_voice.provider
    # Piper is free and offline, so it is used even when cloning runs on the fake engine.
    if _normalize(name) == "piper":
        return registry.get("piper", config=config)
    if _normalize(config.voice.engine) == "fake":
        return registry.get("fake")
    if _normalize(name) == "fake":
        return registry.get(name)
    return registry.get(name, config=config)


def register_provider(name: str, factory: ProviderFactory, *, replace: bool = False) -> None:
    default_registry.register(name, factory, replace=replace)


def get_provider(name: str, **kwargs: Any) -> VoiceProvider:
    return default_registry.get(name, **kwargs)
