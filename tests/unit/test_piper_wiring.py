"""Wiring of the Piper stock-voice provider: config, registry fallback, pricing, voice id."""

from __future__ import annotations

import importlib.util
import logging
from decimal import Decimal
from types import SimpleNamespace

from ddi_ai.agents.voice_producer import resolve_stock_voice
from ddi_ai.config.loader import load_config
from ddi_ai.orchestrator.phases import VoiceHandler
from ddi_ai.voice_engine.providers import registry
from ddi_ai.voice_engine.providers.fake import FakeVoiceProvider
from ddi_ai.voice_engine.providers.piper import PiperVoiceProvider

_real_find_spec = importlib.util.find_spec


def _piper_installed(monkeypatch, installed: bool) -> None:
    def fake_find_spec(name, *args, **kwargs):
        if name == "piper":
            return object() if installed else None
        return _real_find_spec(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)


def test_dev_profile_narrates_with_piper_and_test_stays_fake():
    dev = load_config("dev", env={})
    assert dev.voice.engine == "fake"
    assert dev.voice.stock_voice.provider == "piper"
    assert dev.voice.stock_voice.voice_id == "en_US-lessac-medium"
    assert dev.voice.piper.voice == "en_US-lessac-medium"
    assert load_config("test", env={}).voice.engine == "fake"


def test_registry_builds_piper_when_installed(monkeypatch):
    _piper_installed(monkeypatch, True)
    cfg = load_config("dev", env={}, overrides={"voice": {"piper": {"length_scale": 1.5}}})
    provider = registry.stock_provider_from_config(cfg)
    assert isinstance(provider, PiperVoiceProvider)
    assert provider.voice == "en_US-lessac-medium"
    assert provider.length_scale == 1.5
    assert provider.model_dir == registry.REPO_ROOT / "storage" / "models" / "piper"


def test_registry_falls_back_to_fake_with_warning_when_missing(monkeypatch, caplog):
    _piper_installed(monkeypatch, False)
    cfg = load_config("dev", env={})
    with caplog.at_level(logging.WARNING, logger=registry.__name__):
        provider = registry.stock_provider_from_config(cfg)
    assert isinstance(provider, FakeVoiceProvider)
    assert registry.PIPER_MISSING_WARNING in caplog.text


def test_piper_tts_price_is_free_and_known():
    ctx = SimpleNamespace(config=load_config("dev", env={}))
    price, known, note = VoiceHandler(lambda c: None)._tts_price(ctx, SimpleNamespace(name="piper"))
    assert price == Decimal(0)
    assert known is True
    assert note == "piper: free local TTS"


def test_stock_voice_id_defaults_to_piper_voice():
    cfg = load_config("dev", env={}, overrides={"voice": {"stock_voice": {"voice_id": ""}}})
    voice = resolve_stock_voice(cfg, PiperVoiceProvider(voice=cfg.voice.piper.voice))
    assert voice.provider == "piper"
    assert voice.voice_id == "en_US-lessac-medium"
