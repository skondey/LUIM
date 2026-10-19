"""Background art for thumbnails: Replicate (FLUX / SDXL) or a branded placeholder (task 20.1, Req 4.9).

Generated images are *backgrounds only*. Title text, badges and the Desert
Diamond logo are composited by :mod:`ddi_ai.agents.thumbnail_designer`, so
every prompt forbids text, logos, faces and trademarks
(:func:`build_image_prompt`).

Providers implement :class:`ImageProvider`:

* :class:`ReplicateProvider` talks to the Replicate HTTP API with ``httpx``:
  create a prediction, poll it with backoff until a deadline, then download the
  output (https only, image content type, size cap, decodable by Pillow). The
  token (``REPLICATE_API_TOKEN``, ``config.secrets.replicate_api_token``) is
  sent only to ``image.base_url`` (never to the output CDN), never logged, and
  removed from every error message.
* :class:`BrandedPlaceholderProvider` renders a deterministic abstract
  background (gradient + geometric shapes in the theme colors, seeded by the
  lesson id) with Pillow. Used without a token, with ``--placeholder``, in
  tests, and as the fallback when the API fails or the cost cap is reached.

Models: ``image.model`` (default ``black-forest-labs/flux-schnell``, an
official model run via ``/models/<owner>/<name>/predictions``). A model written
``owner/name:<version>`` runs via ``/predictions`` with that version (needed
for community models such as SDXL).
"""

from __future__ import annotations

import asyncio
import colorsys
import hashlib
import io
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageDraw, ImageFilter
from pydantic import SecretStr

from ddi_ai.llm.client import RetryPolicy, redact

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.brand.kit import BrandKit, SubjectTheme
    from ddi_ai.config.schema import AppConfig

logger = logging.getLogger(__name__)

SleepFn = Callable[[float], Awaitable[Any]]
ClockFn = Callable[[], float]

DEFAULT_MODEL = "black-forest-labs/flux-schnell"
DEFAULT_WIDTH, DEFAULT_HEIGHT = 1344, 768  # FLUX 16:9 output size
ALLOWED_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "canceled"})
MAX_CONCEPT_CHARS = 400
_FLUX_RATIOS = {"1:1": 1.0, "16:9": 16 / 9, "21:9": 21 / 9, "3:2": 1.5, "4:3": 4 / 3,
                "4:5": 0.8, "5:4": 1.25, "2:3": 2 / 3, "3:4": 0.75, "9:16": 9 / 16}

# Text, logo and badges are composited by us; the model must not draw them.
BRAND_CONSTRAINTS: tuple[str, ...] = (
    "no text",
    "no letters or numbers",
    "no logos",
    "no watermarks",
    "no people's faces",
    "no trademarks or brand symbols",
)
NEGATIVE_PROMPT = (
    "text, letters, words, numbers, typography, caption, title, logo, watermark, signature, "
    "trademark, brand symbol, mascot, people, person, face, portrait, hands, user interface, screenshot"
)


class ImageGenerationError(Exception):
    """Image generation failed (message never contains the API token)."""


class ImageConfigError(ImageGenerationError):
    """Missing or rejected credentials / bad model settings."""


class ImageTimeoutError(ImageGenerationError):
    """The prediction did not finish before the deadline."""


# --------------------------------------------------------------------- types


@dataclass(frozen=True)
class ImagePrompt:
    prompt: str
    negative_prompt: str
    palette: tuple[str, ...]


@dataclass(frozen=True)
class ImageRequest:
    prompt: str
    seed: int
    palette: tuple[str, ...]  # hex colors, background first; used by the placeholder
    negative_prompt: str = NEGATIVE_PROMPT
    width: int = DEFAULT_WIDTH
    height: int = DEFAULT_HEIGHT

    @property
    def aspect_ratio(self) -> str:
        """Nearest aspect ratio FLUX accepts (1344x768 -> "16:9")."""
        target = self.width / self.height
        return min(_FLUX_RATIOS, key=lambda r: abs(_FLUX_RATIOS[r] - target))

    @classmethod
    def from_prompt(cls, prompt: ImagePrompt, seed: int, **kwargs: Any) -> ImageRequest:
        return cls(prompt.prompt, seed, prompt.palette, prompt.negative_prompt, **kwargs)


@dataclass
class GeneratedImage:
    data: bytes
    content_type: str
    provider: str
    model: str
    seed: int
    cost_usd: float = 0.0
    prediction_id: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_pil(self) -> Image.Image:
        img = Image.open(io.BytesIO(self.data))
        img.load()
        return img.convert("RGB")


@runtime_checkable
class ImageProvider(Protocol):
    name: str
    model: str
    cost_per_image_usd: float

    async def generate(self, request: ImageRequest) -> GeneratedImage: ...


# -------------------------------------------------------------------- prompts


def seed_for(key: str) -> int:
    """Stable 31-bit seed for a lesson id / course slug."""
    return int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:4], "big") & 0x7FFFFFFF


def _hex_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", h):
        raise ValueError(f"not a hex color: {hex_color!r}")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


_HUES: tuple[tuple[float, str], ...] = (
    (15, "red"), (40, "orange"), (68, "gold"), (160, "green"), (178, "teal"),
    (200, "cyan"), (250, "blue"), (290, "violet"), (335, "magenta"), (361, "red"),
)


def color_words(hex_color: str) -> str:
    """Plain color name plus hex, e.g. ``"navy (#081a45)"`` (derived from the value, not invented)."""
    r, g, b = _hex_rgb(hex_color)
    hue, light, sat = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    if sat < 0.12:
        name = "charcoal" if light < 0.25 else "slate grey" if light < 0.75 else "soft white"
    else:
        name = next(n for bound, n in _HUES if hue * 360 < bound)
        if name == "blue" and light < 0.3:
            name = "navy"
        elif light < 0.3:
            name = f"deep {name}"
        elif light > 0.8:
            name = f"light {name}"
    return f"{name} ({hex_color.lower()})"


def theme_palette(theme: SubjectTheme, kit: BrandKit | None = None) -> tuple[str, ...]:
    """Background first, then accents, then the brand navy (deduplicated)."""
    colors = [theme.background_dark, theme.accent, theme.accent_2]
    if kit is not None:
        colors.append(kit.colors.primary)
    return tuple(dict.fromkeys(c.lower() for c in colors))


def clean_concept(concept: str) -> str:
    """Strip quoted strings (models render them as text), control chars and extra space."""
    text = re.sub(r"[\"“”`][^\"“”`]{0,80}[\"“”`]", " ", concept or "")
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text)
    text = " ".join(text.split()).strip(" .")
    return text[:MAX_CONCEPT_CHARS].rstrip()


def build_image_prompt(concept: str, theme: SubjectTheme, kit: BrandKit | None = None) -> ImagePrompt:
    """Background-art prompt with the brand palette and the no-text / no-logo constraints."""
    palette = theme_palette(theme, kit)
    concept_text = clean_concept(concept) or "abstract layered geometric forms"
    prompt = (
        f"{concept_text}. Abstract modern editorial illustration used as a course thumbnail background; "
        "clean geometric composition, soft depth and light, calm lower-left area left empty for a title overlay. "
        f"Color palette: {', '.join(color_words(c) for c in palette)}; dark, rich background. "
        f"Strictly {', '.join(BRAND_CONSTRAINTS)}."
    )
    return ImagePrompt(prompt=prompt, negative_prompt=NEGATIVE_PROMPT, palette=palette)


# ---------------------------------------------------------------- placeholder


def _mix(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(round(a + (b - a) * t) for a, b in zip(c1, c2))  # type: ignore[return-value]


def render_placeholder(palette: Sequence[str], seed: int, width: int, height: int) -> Image.Image:
    """Deterministic brand-styled abstract background (RGB)."""
    if not palette:
        raise ValueError("palette must contain at least one color")
    rng = random.Random(seed)
    colors = [_hex_rgb(c) for c in palette]
    bg = colors[0]
    accent = colors[1] if len(colors) > 1 else _mix(bg, (255, 255, 255), 0.5)
    accent2 = colors[2] if len(colors) > 2 else accent
    size = (width, height)

    # Vertical gradient: background tinted toward the accent at the top, darker at the bottom.
    top, bottom = _mix(bg, accent, 0.16), _mix(bg, (0, 0, 0), 0.35)
    mask = Image.linear_gradient("L").resize(size)  # 0 at the top, 255 at the bottom
    base = Image.composite(Image.new("RGB", size, bottom), Image.new("RGB", size, top), mask).convert("RGBA")

    # Soft accent glow in the upper right half.
    d = max(2, int(max(width, height) * rng.uniform(0.7, 1.0)))
    glow = Image.new("RGBA", (d, d), (*accent, 0))
    glow.putalpha(Image.radial_gradient("L").resize((d, d)).point(lambda v: max(0, 110 - v)))
    glow_layer = Image.new("RGBA", size, (0, 0, 0, 0))
    gx = int(width * rng.uniform(0.45, 0.8)) - d // 2
    gy = int(height * rng.uniform(0.0, 0.35)) - d // 2
    glow_layer.paste(glow, (gx, gy), glow)
    base = Image.alpha_composite(base, glow_layer)

    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    unit = min(width, height)
    for i in range(rng.randint(6, 9)):
        color = accent if i % 2 == 0 else accent2
        alpha = rng.randint(40, 120)
        cx = rng.uniform(0.35, 1.05) * width  # keep the lower-left title area calmer
        cy = rng.uniform(-0.1, 0.9) * height
        r = rng.uniform(0.08, 0.32) * unit
        kind = rng.choice(("diamond", "ring", "hexagon", "streak"))
        stroke = max(2, int(unit * rng.uniform(0.004, 0.012)))
        if kind == "diamond":
            pts = [(cx, cy - r), (cx + r * 0.62, cy), (cx, cy + r), (cx - r * 0.62, cy)]
            draw.polygon(pts, fill=(*color, alpha // 3), outline=(*color, alpha), width=stroke)
        elif kind == "ring":
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(*color, alpha), width=stroke)
        elif kind == "hexagon":
            draw.regular_polygon((cx, cy, r), 6, rotation=rng.uniform(0, 60), fill=(*color, alpha // 4),
                                 outline=(*color, alpha), width=stroke)
        else:
            dx = rng.uniform(0.3, 0.6) * width
            draw.line((cx - dx, cy + dx * 0.35, cx + dx, cy - dx * 0.35), fill=(*color, alpha), width=stroke)
    layer = layer.filter(ImageFilter.GaussianBlur(radius=max(1.0, unit / 360)))
    return Image.alpha_composite(base, layer).convert("RGB")


def png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class BrandedPlaceholderProvider:
    """Offline, deterministic, free background renderer (same seed -> same bytes)."""

    name = "placeholder"
    model = "branded-placeholder-v1"
    cost_per_image_usd = 0.0

    async def generate(self, request: ImageRequest) -> GeneratedImage:
        img = render_placeholder(request.palette, request.seed, request.width, request.height)
        return GeneratedImage(png_bytes(img), "image/png", self.name, self.model, request.seed)


# ------------------------------------------------------------------ replicate


_PREDICTION_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_MODEL = re.compile(r"^[a-z0-9][a-z0-9_.-]*/[a-z0-9][a-z0-9_.-]*(?::[0-9a-f]{16,128})?$")


class ReplicateProvider:
    """Replicate predictions API client (create -> poll -> download)."""

    name = "replicate"

    def __init__(
        self,
        token: SecretStr | str,
        *,
        model: str = DEFAULT_MODEL,
        base_url: str = "https://api.replicate.com/v1",
        timeout_seconds: float = 120.0,
        poll_interval_seconds: float = 1.0,
        max_poll_interval_seconds: float = 8.0,
        max_download_bytes: int = 20_000_000,
        cost_per_image_usd: float = 0.003,
        max_retries: int = 3,
        client: httpx.AsyncClient | None = None,
        sleep: SleepFn = asyncio.sleep,
        clock: ClockFn = time.monotonic,
        retry_policy: RetryPolicy | None = None,
    ) -> None:
        raw = token.get_secret_value() if isinstance(token, SecretStr) else str(token)
        if not raw.strip():
            raise ImageConfigError("REPLICATE_API_TOKEN is not set")
        if not _MODEL.match(model.strip().lower()):
            raise ImageConfigError(f"invalid Replicate model id {model!r}; expected owner/name[:version]")
        self._token = SecretStr(raw.strip())
        self.model = model.strip()
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.max_poll_interval_seconds = max(poll_interval_seconds, max_poll_interval_seconds)
        self.max_download_bytes = max_download_bytes
        self.cost_per_image_usd = cost_per_image_usd
        self.max_retries = max_retries
        self._client = client
        self._sleep = sleep
        self._clock = clock
        self._retry = retry_policy or RetryPolicy(base_delay=1.0, max_delay=10.0)

    def __repr__(self) -> str:  # never shows the token
        return f"ReplicateProvider(model={self.model!r}, base_url={self.base_url!r})"

    # ------------------------------------------------------------ helpers

    def _secrets(self) -> list[str]:
        return [self._token.get_secret_value()]

    def _redact(self, text: str) -> str:
        return redact(text, self._secrets())

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token.get_secret_value()}", "Content-Type": "application/json"}

    @property
    def is_flux(self) -> bool:
        return "flux" in self.model.lower()

    def build_input(self, request: ImageRequest) -> dict[str, Any]:
        if self.is_flux:
            # FLUX has no negative prompt; the constraints are already in the prompt.
            return {
                "prompt": request.prompt,
                "aspect_ratio": request.aspect_ratio,
                "output_format": "png",
                "num_outputs": 1,
                "seed": request.seed,
            }
        return {
            "prompt": request.prompt,
            "negative_prompt": request.negative_prompt,
            "width": request.width - request.width % 8,
            "height": request.height - request.height % 8,
            "num_outputs": 1,
            "seed": request.seed,
        }

    def _create_call(self, request: ImageRequest) -> tuple[str, dict[str, Any]]:
        payload: dict[str, Any] = {"input": self.build_input(request)}
        if ":" in self.model:
            payload["version"] = self.model.split(":", 1)[1]
            return f"{self.base_url}/predictions", payload
        return f"{self.base_url}/models/{self.model}/predictions", payload

    def _get_url(self, prediction: dict[str, Any]) -> str:
        pid = str(prediction.get("id") or "")
        url = ((prediction.get("urls") or {}).get("get")) if isinstance(prediction.get("urls"), dict) else None
        base = urlsplit(self.base_url)
        if isinstance(url, str):
            parts = urlsplit(url)
            if (parts.scheme, parts.netloc) == (base.scheme, base.netloc):
                return url  # same host: safe to send the token
        if not _PREDICTION_ID.match(pid):
            raise ImageGenerationError("Replicate response has no valid prediction id")
        return f"{self.base_url}/predictions/{pid}"

    def _remaining(self, deadline: float) -> float:
        return deadline - self._clock()

    async def _request(
        self, client: httpx.AsyncClient, method: str, url: str, deadline: float, json: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Authenticated API call with retries on 429 / 5xx / transport errors."""
        attempt = 0
        while True:
            remaining = self._remaining(deadline)
            if remaining <= 0:
                raise ImageTimeoutError(f"Replicate {method} timed out after {self.timeout_seconds:g}s")
            retry_after: float | None = None
            try:
                resp = await client.request(method, url, json=json, headers=self._headers(),
                                            timeout=min(30.0, remaining))
            except httpx.TimeoutException as exc:
                problem = f"request timeout ({type(exc).__name__})"
            except httpx.TransportError as exc:
                problem = f"connection error ({type(exc).__name__}: {self._redact(str(exc))[:200]})"
            else:
                code = resp.status_code
                if code in (401, 403):
                    raise ImageConfigError(f"Replicate rejected REPLICATE_API_TOKEN (HTTP {code})")
                if code == 429 or code >= 500:
                    problem = f"HTTP {code}"
                    try:
                        retry_after = float(resp.headers.get("retry-after", ""))
                    except ValueError:
                        retry_after = None
                elif code >= 400:
                    raise ImageGenerationError(f"Replicate HTTP {code}: {self._redact(resp.text)[:300]}")
                else:
                    try:
                        data = resp.json()
                    except ValueError as exc:
                        raise ImageGenerationError("Replicate returned invalid JSON") from exc
                    if not isinstance(data, dict):
                        raise ImageGenerationError("Replicate returned an unexpected JSON value")
                    return data
            if attempt >= self.max_retries:
                raise ImageGenerationError(f"Replicate {method} failed after {attempt + 1} attempts: {problem}")
            delay = retry_after if retry_after is not None else self._retry.delay(attempt)
            attempt += 1
            logger.warning("Replicate %s: %s; retry %d in %.1fs", method, problem, attempt, delay)
            await self._sleep(max(0.0, min(delay, self._remaining(deadline))))

    async def _cancel(self, client: httpx.AsyncClient, prediction: dict[str, Any]) -> None:
        pid = str(prediction.get("id") or "")
        if not _PREDICTION_ID.match(pid):
            return
        try:
            await client.post(f"{self.base_url}/predictions/{pid}/cancel", headers=self._headers(), timeout=5.0)
        except httpx.HTTPError:
            logger.debug("cancel of Replicate prediction %s failed", pid)

    async def _poll(self, client: httpx.AsyncClient, prediction: dict[str, Any], deadline: float) -> dict[str, Any]:
        interval = self.poll_interval_seconds
        url = self._get_url(prediction)
        pid = prediction.get("id")
        try:
            while str(prediction.get("status")) not in TERMINAL_STATUSES:
                remaining = self._remaining(deadline)
                if remaining <= 0:
                    raise ImageTimeoutError(
                        f"Replicate prediction {pid} not finished after {self.timeout_seconds:g}s"
                    )
                await self._sleep(min(interval, remaining))
                interval = min(self.max_poll_interval_seconds, interval * 1.5)
                prediction = await self._request(client, "GET", url, deadline)
        except ImageTimeoutError:
            await self._cancel(client, {"id": pid})  # do not keep paying for an abandoned prediction
            raise
        return prediction

    @staticmethod
    def _output_url(prediction: dict[str, Any]) -> str:
        out = prediction.get("output")
        if isinstance(out, list):
            out = next((o for o in out if isinstance(o, str)), None)
        if not isinstance(out, str) or not out:
            raise ImageGenerationError("Replicate prediction succeeded without an output URL")
        return out

    async def _download(self, client: httpx.AsyncClient, url: str, deadline: float) -> tuple[bytes, str]:
        if urlsplit(url).scheme != "https":
            raise ImageGenerationError("Replicate output URL is not https")
        remaining = self._remaining(deadline)
        if remaining <= 0:
            raise ImageTimeoutError("no time left to download the Replicate output")
        try:
            # No Authorization header: the output lives on a public CDN host.
            async with client.stream("GET", url, timeout=min(60.0, remaining)) as resp:
                if resp.status_code != 200:
                    raise ImageGenerationError(f"image download failed (HTTP {resp.status_code})")
                ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                if ctype not in ALLOWED_IMAGE_TYPES:
                    raise ImageGenerationError(f"image download has unexpected content type {ctype or '(none)'!r}")
                length = resp.headers.get("content-length")
                if length and length.isdigit() and int(length) > self.max_download_bytes:
                    raise ImageGenerationError(f"image is larger than {self.max_download_bytes} bytes")
                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    buf += chunk
                    if len(buf) > self.max_download_bytes:
                        raise ImageGenerationError(f"image is larger than {self.max_download_bytes} bytes")
        except httpx.TimeoutException as exc:
            raise ImageTimeoutError("image download timed out") from exc
        except httpx.HTTPError as exc:
            raise ImageGenerationError(f"image download failed: {type(exc).__name__}") from exc
        try:
            with Image.open(io.BytesIO(bytes(buf))) as img:
                img.verify()
        except Exception as exc:  # Pillow raises several types for bad data
            raise ImageGenerationError("downloaded file is not a valid image") from exc
        return bytes(buf), ctype

    # ---------------------------------------------------------------- API

    async def generate(self, request: ImageRequest) -> GeneratedImage:
        deadline = self._clock() + self.timeout_seconds
        if self._client is not None:
            return await self._generate(self._client, request, deadline)
        async with httpx.AsyncClient(follow_redirects=True) as client:
            return await self._generate(client, request, deadline)

    async def _generate(self, client: httpx.AsyncClient, request: ImageRequest, deadline: float) -> GeneratedImage:
        url, payload = self._create_call(request)
        prediction = await self._request(client, "POST", url, deadline, json=payload)
        prediction = await self._poll(client, prediction, deadline)
        status = str(prediction.get("status"))
        if status != "succeeded":
            detail = self._redact(str(prediction.get("error") or status))[:300]
            raise ImageGenerationError(f"Replicate prediction {status}: {detail}")
        data, ctype = await self._download(client, self._output_url(prediction), deadline)
        logger.info("Replicate image model=%s prediction=%s bytes=%d", self.model, prediction.get("id"), len(data))
        return GeneratedImage(data, ctype, self.name, self.model, request.seed, self.cost_per_image_usd,
                              str(prediction.get("id")))


# -------------------------------------------------------------------- factory


def get_image_provider(
    config: AppConfig,
    *,
    placeholder: bool = False,
    model: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> ImageProvider:
    """Replicate when configured with a token, else the branded placeholder.

    ``model`` may be a key of ``image.models`` ("sdxl") or a full model id.
    """
    img = config.image
    token = config.secrets.replicate_api_token
    has_token = token is not None and bool(token.get_secret_value().strip())
    if placeholder or img.provider == "placeholder" or not has_token:
        if not placeholder and img.provider == "replicate" and not has_token:
            logger.info("REPLICATE_API_TOKEN is not set; using the branded placeholder renderer")
        return BrandedPlaceholderProvider()
    model_id = img.models.get(model, model) if model else img.model
    return ReplicateProvider(
        token,  # type: ignore[arg-type]
        model=model_id,
        base_url=img.base_url,
        timeout_seconds=img.timeout_seconds,
        poll_interval_seconds=img.poll_interval_seconds,
        max_poll_interval_seconds=img.max_poll_interval_seconds,
        max_download_bytes=img.max_download_bytes,
        cost_per_image_usd=img.cost_per_image_usd,
        client=client,
    )


__all__ = [
    "ALLOWED_IMAGE_TYPES",
    "BRAND_CONSTRAINTS",
    "BrandedPlaceholderProvider",
    "GeneratedImage",
    "ImageConfigError",
    "ImageGenerationError",
    "ImagePrompt",
    "ImageProvider",
    "ImageRequest",
    "ImageTimeoutError",
    "NEGATIVE_PROMPT",
    "ReplicateProvider",
    "build_image_prompt",
    "clean_concept",
    "color_words",
    "get_image_provider",
    "png_bytes",
    "render_placeholder",
    "seed_for",
    "theme_palette",
]
