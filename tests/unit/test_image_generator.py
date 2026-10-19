"""Unit tests for ddi_ai.image.generator (task 20.1). No network: httpx.MockTransport."""

from __future__ import annotations

import io
import json

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from PIL import Image

from ddi_ai.brand.kit import load_brand_kit, theme_for
from ddi_ai.config.loader import load_config
from ddi_ai.image.generator import (
    BRAND_CONSTRAINTS,
    BrandedPlaceholderProvider,
    ImageConfigError,
    ImageGenerationError,
    ImageRequest,
    ImageTimeoutError,
    ReplicateProvider,
    build_image_prompt,
    color_words,
    get_image_provider,
    png_bytes,
    render_placeholder,
    seed_for,
)

TOKEN = "r8_TestToken0123456789abcdef"
API = "https://api.replicate.com/v1"
OUT_URL = "https://replicate.delivery/xezq/abc/out-0.png"
KIT = load_brand_kit()
TECH = theme_for(KIT, "software")


def small_png(color=(10, 20, 60)) -> bytes:
    return png_bytes(Image.new("RGB", (64, 36), color))


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.t

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        self.t += delay


def make_provider(handler, clock: FakeClock | None = None, **kwargs) -> tuple[ReplicateProvider, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    clock = clock or FakeClock()
    client = httpx.AsyncClient(transport=httpx.MockTransport(record))
    kwargs.setdefault("timeout_seconds", 30)
    provider = ReplicateProvider(TOKEN, client=client, sleep=clock.sleep, clock=clock, **kwargs)
    return provider, seen


def request() -> ImageRequest:
    prompt = build_image_prompt("layered containers", TECH, KIT)
    return ImageRequest.from_prompt(prompt, seed_for("docker/s01e01"))


def prediction(status: str, **extra) -> dict:
    return {"id": "pred123", "status": status, "urls": {"get": f"{API}/predictions/pred123"}, **extra}


# ------------------------------------------------------------------ placeholder


@settings(max_examples=15, deadline=None)
@given(seed=st.integers(min_value=0, max_value=2**31 - 1))
def test_placeholder_is_deterministic_per_seed(seed):
    """Same palette + seed -> identical pixels. **Validates: Requirements 4.9**"""
    palette = ("#0b1630", "#22d3ee", "#e8c547")
    a = render_placeholder(palette, seed, 96, 54)
    b = render_placeholder(palette, seed, 96, 54)
    assert a.size == (96, 54)
    assert a.tobytes() == b.tobytes()


async def test_placeholder_provider_bytes_stable_and_seed_sensitive():
    p = BrandedPlaceholderProvider()
    req = request()
    one, two = await p.generate(req), await p.generate(req)
    assert one.data == two.data and one.cost_usd == 0.0 and one.content_type == "image/png"
    other = await p.generate(ImageRequest.from_prompt(build_image_prompt("x", TECH, KIT), seed_for("docker/s01e02")))
    assert other.data != one.data
    assert one.to_pil().size == (req.width, req.height)


# ---------------------------------------------------------------------- prompt


@settings(max_examples=30, deadline=None)
@given(concept=st.text(max_size=300))
def test_prompt_always_has_brand_constraints(concept):
    """Every prompt forbids text/logos/faces/trademarks and names the palette. **Validates: Requirements 4.9**"""
    p = build_image_prompt(concept, TECH, KIT)
    for rule in BRAND_CONSTRAINTS:
        assert rule in p.prompt
    for color in (TECH.background_dark, TECH.accent, TECH.accent_2):
        assert color in p.prompt
    assert "text" in p.negative_prompt and "logo" in p.negative_prompt and "face" in p.negative_prompt


def test_prompt_strips_quoted_text_and_names_colors():
    p = build_image_prompt('a whale with a sign reading "DOCKER RULES"', TECH, KIT)
    assert "DOCKER RULES" not in p.prompt
    assert "no text" in p.prompt and "no logos" in p.prompt
    assert p.palette[0] == TECH.background_dark
    assert color_words("#081a45").startswith("navy")
    assert color_words("#e8c547").startswith("gold")


def test_aspect_ratio_and_model_inputs():
    req = request()
    assert req.aspect_ratio == "16:9"
    flux = ReplicateProvider(TOKEN)
    assert flux.build_input(req)["aspect_ratio"] == "16:9" and "negative_prompt" not in flux.build_input(req)
    sdxl = ReplicateProvider(TOKEN, model="stability-ai/sdxl:" + "a" * 64)
    body = sdxl.build_input(req)
    assert body["negative_prompt"] and body["width"] % 8 == 0
    url, payload = sdxl._create_call(req)
    assert url == f"{API}/predictions" and payload["version"] == "a" * 64


# ------------------------------------------------------------------- replicate


async def test_replicate_create_poll_download_success():
    polls = iter(["processing", "succeeded"])

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            assert req.url.path == "/v1/models/black-forest-labs/flux-schnell/predictions"
            body = json.loads(req.content)
            assert body["input"]["seed"] == request().seed and "no text" in body["input"]["prompt"]
            return httpx.Response(201, json=prediction("starting"))
        if req.url.host == "api.replicate.com":
            status = next(polls)
            return httpx.Response(200, json=prediction(status, output=[OUT_URL] if status == "succeeded" else None))
        return httpx.Response(200, content=small_png(), headers={"content-type": "image/png"})

    clock = FakeClock()
    provider, seen = make_provider(handler, clock, poll_interval_seconds=1.0, max_poll_interval_seconds=1.2)
    img = await provider.generate(request())
    assert img.provider == "replicate" and img.prediction_id == "pred123"
    assert Image.open(io.BytesIO(img.data)).size == (64, 36)
    api_calls = [r for r in seen if r.url.host == "api.replicate.com"]
    assert all(r.headers["authorization"] == f"Bearer {TOKEN}" for r in api_calls)
    download = [r for r in seen if r.url.host == "replicate.delivery"]
    assert len(download) == 1 and "authorization" not in download[0].headers  # token never leaves the API host
    assert clock.sleeps == [1.0, 1.2]  # backoff, capped
    assert TOKEN not in repr(provider)


async def test_replicate_retries_429_then_succeeds():
    calls = {"post": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            calls["post"] += 1
            if calls["post"] == 1:
                return httpx.Response(429, headers={"retry-after": "2"})
            return httpx.Response(201, json=prediction("succeeded", output=OUT_URL))
        return httpx.Response(200, content=small_png(), headers={"content-type": "image/png"})

    clock = FakeClock()
    provider, _ = make_provider(handler, clock)
    await provider.generate(request())
    assert calls["post"] == 2 and clock.sleeps[0] == 2.0


async def test_replicate_failed_prediction_redacts_token():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            return httpx.Response(201, json=prediction("starting"))
        return httpx.Response(200, json=prediction("failed", error=f"bad input; auth was {TOKEN}"))

    provider, _ = make_provider(handler)
    with pytest.raises(ImageGenerationError) as info:
        await provider.generate(request())
    assert "failed" in str(info.value) and TOKEN not in str(info.value)


async def test_replicate_auth_error_has_no_token():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": f"Invalid token {TOKEN}"})

    provider, _ = make_provider(handler)
    with pytest.raises(ImageConfigError) as info:
        await provider.generate(request())
    assert TOKEN not in str(info.value)


async def test_replicate_bad_request_body_is_redacted():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(422, text=f"invalid input, token={TOKEN}")

    provider, _ = make_provider(handler)
    with pytest.raises(ImageGenerationError) as info:
        await provider.generate(request())
    assert "422" in str(info.value) and TOKEN not in str(info.value)


async def test_replicate_timeout_cancels_prediction():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path.endswith("/cancel"):
            return httpx.Response(200, json=prediction("canceled"))
        if req.method == "POST":
            return httpx.Response(201, json=prediction("starting"))
        return httpx.Response(200, json=prediction("processing"))

    provider, seen = make_provider(handler, timeout_seconds=5, poll_interval_seconds=1.0)
    with pytest.raises(ImageTimeoutError) as info:
        await provider.generate(request())
    assert TOKEN not in str(info.value)
    assert any(r.url.path == "/v1/predictions/pred123/cancel" for r in seen)


async def test_replicate_rejects_non_image_and_oversized_downloads():
    def html(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            return httpx.Response(201, json=prediction("succeeded", output=OUT_URL))
        return httpx.Response(200, text="<html>", headers={"content-type": "text/html"})

    provider, _ = make_provider(html)
    with pytest.raises(ImageGenerationError, match="content type"):
        await provider.generate(request())

    def big(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            return httpx.Response(201, json=prediction("succeeded", output=OUT_URL))
        return httpx.Response(200, content=small_png(), headers={"content-type": "image/png"})

    provider, _ = make_provider(big, max_download_bytes=50)
    with pytest.raises(ImageGenerationError, match="larger"):
        await provider.generate(request())


async def test_poll_url_on_foreign_host_is_not_trusted():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            return httpx.Response(201, json={"id": "pred123", "status": "starting",
                                             "urls": {"get": "https://evil.example/steal"}})
        if req.url.host == "api.replicate.com":
            return httpx.Response(200, json=prediction("succeeded", output=OUT_URL))
        return httpx.Response(200, content=small_png(), headers={"content-type": "image/png"})

    provider, seen = make_provider(handler)
    await provider.generate(request())
    assert not any(r.url.host == "evil.example" for r in seen)


# --------------------------------------------------------------------- factory


def test_factory_uses_placeholder_without_token_and_replicate_with_one():
    base_env = {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef"}
    assert isinstance(get_image_provider(load_config("test", env=base_env)), BrandedPlaceholderProvider)
    cfg = load_config("test", env={**base_env, "REPLICATE_API_TOKEN": TOKEN})
    provider = get_image_provider(cfg)
    assert isinstance(provider, ReplicateProvider) and provider.model == "black-forest-labs/flux-schnell"
    assert get_image_provider(cfg, model="sdxl").model == "stability-ai/sdxl"
    assert isinstance(get_image_provider(cfg, placeholder=True), BrandedPlaceholderProvider)
    assert TOKEN not in repr(cfg.secrets)
