"""Pydantic schemas for the merged LUIM configuration.

Every model forbids unknown keys so a typo in YAML (or in a ``LUIM__`` env
override) fails loudly instead of being silently ignored.

Secrets live only in :class:`SecretsSection`. The loader refuses a
``secrets`` section in YAML; values come from environment variables / ``.env``
and are ``SecretStr`` so they never appear in ``repr`` or dumps.
"""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

Profile = Literal["dev", "test", "prod"]
Mode = Literal["auto", "review", "plan-only"]
CookieSameSite = Literal["strict", "none"]
LLMProvider = Literal["anthropic", "openai", "azure"]
LLMParam = Literal["temperature", "response_format", "top_p", "max_tokens"]
VoiceProvider = Literal["elevenlabs", "cartesia", "xtts", "f5tts", "playht"]
FallbackStep = Literal["cloned_voice", "alternate_provider", "stock_voice"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
X264Preset = Literal[
    "ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"
]

# Default dev password from .env.example / docker-compose. Rejected in strict (prod) checks.
DEV_DEFAULT_DB_PASSWORD = "ddi_ai_dev_password"
# Default app.name (Req 1.4). Names the application in system contexts only; the Org Product_Name
# is a Branding_Field (luim.branding).
DEFAULT_APP_NAME = "LUIM"
APP_NAME_MAX_CHARS = 40
SECRET_KEY_PLACEHOLDER_PREFIX = "change_me"
MIN_SECRET_KEY_LENGTH = 32
# Relative paths in the config (e.g. assistant.knowledge_base_dir) resolve against the repo root.
REPO_ROOT = Path(__file__).resolve().parents[2]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_default=True)


# ---------------------------------------------------------- bounded numbers


def _as_number(value: object) -> float | None:
    """Finite number from int / float / Decimal / numeric string; None otherwise (bools too)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def bounded(
    setting: str,
    lo: float,
    hi: float,
    *,
    unit: str = "",
    integer: bool = False,
    optional: bool = False,
    lo_exclusive: bool = False,
) -> BeforeValidator:
    """Range check whose error names the setting and its permitted range (Req 1.8, 2.6, 29.11, 30.11, 32.14).

    Non-numeric input, bools, NaN / infinity, out-of-range values and (``integer``)
    non-whole numbers are all refused with the same message. ``optional``: None passes
    (an unset override). The offending value is never echoed (see ConfigError).
    """
    lower = f"greater than {lo:g}{unit}" if lo_exclusive else f"from {lo:g}{unit}"
    upper = f"and at most {hi:g}{unit}" if lo_exclusive else f"to {hi:g}{unit} inclusive"
    kind = "a whole number" if integer else "a number"
    message = f"{setting} must be {kind} {lower} {upper}"

    def check(value: object) -> object:
        if value is None and optional:
            return None
        number = _as_number(value)
        if number is None:
            raise PydanticCustomError("config_range", message)
        above_lo = lo < number if lo_exclusive else lo <= number
        if not (above_lo and number <= hi) or (integer and not number.is_integer()):
            raise PydanticCustomError("config_range", message)
        return int(number) if integer else number

    return BeforeValidator(check)


def money(
    setting: str,
    lo: float,
    hi: float,
    *,
    optional: bool = False,
    lo_exclusive: bool = False,
) -> BeforeValidator:
    """USD amount as an exact ``Decimal``, range-checked by :func:`bounded` (same error wording).

    The decimal is built from the configured text (``str(value)``), never from a
    binary float, so ``0.10`` stays ``Decimal("0.1")``.
    """
    check = bounded(setting, lo, hi, unit=" USD", optional=optional, lo_exclusive=lo_exclusive).func

    def to_decimal(value: object) -> object:
        if check(value) is None:  # only an unset optional value
            return None
        if isinstance(value, Decimal):
            return value
        return Decimal(str(value).strip())

    return BeforeValidator(to_decimal)


_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]+$")


def email_address(setting: str) -> BeforeValidator:
    """Optional plain email address (``name@example.com``). None or blank: unset."""
    message = f"{setting} must be an email address like name@example.com"

    def check(value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if not isinstance(value, str) or len(value.strip()) > 254 or not _EMAIL.match(value.strip()):
            raise PydanticCustomError("config_email", message)
        return value.strip()

    return BeforeValidator(check)


def _http_base_url(setting: str) -> BeforeValidator:
    """Optional http(s) base URL with no query or fragment; a trailing slash is dropped."""
    message = f"{setting} must be an http(s) URL like https://learn.example.com"

    def check(value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if not isinstance(value, str):
            raise PydanticCustomError("config_url", message)
        text = value.strip()
        try:
            parts = urlsplit(text)
            parts.port  # noqa: B018 - raises ValueError on a bad port
        except ValueError:
            raise PydanticCustomError("config_url", message) from None
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment:
            raise PydanticCustomError("config_url", message)
        return text.rstrip("/")

    return BeforeValidator(check)


# --------------------------------------------------------------------------- app


def _app_name(value: object) -> object:
    """``app.name``: NFC-normalised, 1 to 40 code points, no control characters (Req 1.4, 4.9).

    Surrounding whitespace is dropped first. The validated value is the normalised text.
    """
    message = f"app.name must be 1 to {APP_NAME_MAX_CHARS} characters with no control characters"
    if not isinstance(value, str):
        raise PydanticCustomError("config_app_name", message)
    text = unicodedata.normalize("NFC", value.strip())
    if not 1 <= len(text) <= APP_NAME_MAX_CHARS or _has_control_chars(text):
        raise PydanticCustomError("config_app_name", message)
    return text


class AppSection(StrictModel):
    name: Annotated[str, BeforeValidator(_app_name)] = DEFAULT_APP_NAME
    environment: str = "development"
    log_level: LogLevel = "INFO"
    debug: bool = False
    # OPERATOR (prod): public URL of the dashboard. Checkout success / cancel URLs and
    # email links are derived from it.
    public_base_url: Annotated[str | None, _http_base_url("app.public_base_url")] = None

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper(cls, v: object) -> object:
        return v.upper() if isinstance(v, str) else v


# ------------------------------------------------------------- infrastructure


def _check_scheme(url: str, allowed: set[str], what: str) -> str:
    scheme = url.partition("://")[0].split("+", 1)[0].lower()
    if "://" not in url or scheme not in allowed:
        raise ValueError(f"{what} must start with one of {sorted(allowed)} followed by '://'")
    return url


class DatabaseSection(StrictModel):
    # repr=False keeps the password out of repr(); dumps are masked by the loader.
    url: str = Field(repr=False)
    echo: bool = False

    @field_validator("url")
    @classmethod
    def _postgres(cls, v: str) -> str:
        return _check_scheme(v, {"postgresql", "postgres"}, "database.url")


class RedisSection(StrictModel):
    url: str = Field(repr=False)

    @field_validator("url")
    @classmethod
    def _redis(cls, v: str) -> str:
        return _check_scheme(v, {"redis", "rediss"}, "redis.url")


class S3Section(StrictModel):
    endpoint: str | None = None
    bucket: str | None = None
    region: str | None = None


class StorageSection(StrictModel):
    backend: Literal["local", "s3"] = "local"
    path: Path = Path("./storage")
    s3: S3Section = Field(default_factory=S3Section)


# ------------------------------------------------------------------------ llm


class ModelRoute(StrictModel):
    provider: LLMProvider
    model: str = Field(min_length=1)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, gt=0)


class AzureSection(StrictModel):
    """Non-secret Azure OpenAI settings (AZURE_API_BASE / AZURE_API_VERSION). Key lives in secrets."""

    api_base: str | None = None
    api_version: str | None = None


class ModelPrice(StrictModel):
    """Your actual USD rate per 1M tokens for one model (``llm.pricing``)."""

    input_per_mtok: Decimal = Field(ge=0)
    output_per_mtok: Decimal = Field(default=Decimal(0), ge=0)


class LLMSection(StrictModel):
    default_provider: LLMProvider
    default_model: str = Field(min_length=1)
    # None -> never send temperature (some newer models reject it).
    temperature: float | None = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: int = Field(default=4096, gt=0)
    timeout_seconds: float = Field(default=120, gt=0)
    max_retries: int = Field(default=3, ge=0, le=10)
    # role name (planner, researcher, scriptwriter, ...) -> model
    router: dict[str, ModelRoute] = Field(default_factory=dict)
    # Only used when a route's provider is "azure" (model = deployment name).
    azure: AzureSection = Field(default_factory=AzureSection)
    # model name (bare or provider-prefixed) -> request params never sent to it.
    # The client also learns these at runtime from provider "unsupported parameter" errors.
    unsupported_params: dict[str, list[LLMParam]] = Field(default_factory=dict)
    # model name (bare or provider-prefixed) -> your rates. Checked before LiteLLM's
    # price table and the built-in estimates (luim.llm.usage).
    pricing: dict[str, ModelPrice] = Field(default_factory=dict)


# ---------------------------------------------------------------------- voice


class VoiceQuality(StrictModel):
    min_speaker_similarity: float = Field(default=0.80, ge=0.0, le=1.0)
    max_wer: float = Field(default=0.03, ge=0.0, le=1.0)
    # Artifact detection (Req 10.5): silence runs longer than this are flagged.
    max_silence_seconds: float = Field(default=3.0, gt=0.0, le=60.0)
    # RMS level change between adjacent speech windows above this is a volume jump.
    max_volume_jump_db: float = Field(default=15.0, gt=0.0, le=60.0)
    target_lufs: float = Field(default=-16.0, ge=-70.0, le=0.0)
    max_true_peak_db: float = Field(default=-1.0, ge=-20.0, le=0.0)
    auto_retry: bool = True
    max_retries: int = Field(default=3, ge=0, le=10)


class ElevenLabsSection(StrictModel):
    """Non-secret ElevenLabs settings. The key is ``ELEVENLABS_API_KEY`` (secrets only)."""

    model: str = "eleven_turbo_v2_5"
    stability: float = Field(default=0.5, ge=0.0, le=1.0)
    similarity_boost: float = Field(default=0.75, ge=0.0, le=1.0)
    style: float = Field(default=0.0, ge=0.0, le=1.0)
    base_url: str = "https://api.elevenlabs.io"
    # <codec>_<sample_rate>[_<kbps>], e.g. mp3_44100_128, pcm_24000
    output_format: str = Field(default="mp3_44100_128", pattern=r"^[a-z0-9]+_\d+(?:_\d+)?$")
    timeout_seconds: float = Field(default=60.0, gt=0)
    max_retries: int = Field(default=3, ge=0, le=10)
    # ElevenLabs instant cloning accepts at most 25 files per request; more clips are merged.
    max_clone_samples: int = Field(default=25, ge=1, le=25)
    # Bugfix 2.19: narration stops before sending more than this many characters (1 credit
    # per character) to ElevenLabs in one run; raise it to approve more. None: no cap.
    credit_cap: int | None = Field(default=None, ge=0)

    @field_validator("base_url")
    @classmethod
    def _https(cls, v: str) -> str:
        return _check_scheme(v, {"https", "http"}, "voice.elevenlabs.base_url").rstrip("/")


class XTTSSection(StrictModel):
    """Self-hosted XTTS-v2 server (task 31.3, docs/voice_xtts.md). No auth: keep it on a private network."""

    base_url: str = "http://localhost:8020"
    language: str = Field(default="en", pattern=r"^[a-z]{2}(?:-[a-z]{2})?$")
    cache_dir: str = "data/voice/xtts_cache"  # speaker latents, keyed by sample sha256
    timeout_seconds: float = Field(default=120.0, gt=0)
    stream_chunk_size: int = Field(default=20, gt=0, le=400)

    @field_validator("base_url")
    @classmethod
    def _http(cls, v: str) -> str:
        return _check_scheme(v, {"https", "http"}, "voice.xtts.base_url").rstrip("/")


class VoiceNarrationSection(StrictModel):
    """Lesson narration synthesis (task 13.1)."""

    max_chunk_chars: int = Field(default=800, ge=100, le=5000)  # longer sections split at sentences
    concurrency: int = Field(default=3, gt=0, le=16)  # synthesis calls in flight per lesson
    crossfade_ms: int = Field(default=40, ge=0, le=500)  # numpy path: overlap between chunks
    gap_ms: int = Field(default=120, ge=0, le=2000)  # stdlib path (no numpy): silence between chunks
    # Provider output format override (e.g. pcm_24000). None: provider default when MP3
    # can be decoded (requirements-voice.txt), else PCM is requested.
    output_format: str | None = Field(default=None, pattern=r"^[a-z0-9]+_\d+(?:_\d+)?$")


class StockVoiceSection(StrictModel):
    """Stock (premade, non-cloned) narration voice used when a run has no voice profile.

    A stock voice is the provider's own synthetic voice, not anyone's cloned
    likeness, so no consent record is needed. Cloned voices always go through a
    voice profile and its consent checks; a run that names a profile never falls
    back to the stock voice.
    """

    enabled: bool = True
    provider: str = Field(default="elevenlabs", pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    # Premade voice id from the provider's library (ElevenLabs: Voices -> Default voices).
    # Empty: narration is skipped with a message asking you to set it (no id is guessed).
    # The offline fake provider (dev/test) always uses its built-in stock voice.
    voice_id: str = Field(default="", max_length=128, pattern=r"^[A-Za-z0-9_-]*$")
    label: str | None = Field(default=None, max_length=100)  # display name for logs / credits
    # None -> voice.elevenlabs.model (only used when provider is elevenlabs).
    model_id: str | None = None
    # Your provider rate in USD per 1,000 characters. None: cost recorded as 0 with
    # cost_known=false and a warning (no price is assumed). Applies to narration
    # synthesized through this provider (stock or cloned; the provider bills per character).
    usd_per_1k_chars: Decimal | None = Field(default=None, ge=0)


class PiperSection(StrictModel):
    """Free, offline Piper TTS (``pip install -r requirements-voice.txt``). Stock voice only."""

    voice: str = Field(default="en_US-lessac-medium", pattern=r"^[A-Za-z]{2,3}_[A-Za-z]{2}-[A-Za-z0-9_-]+-[a-z_]+$")
    model_dir: str = Field(default="storage/models/piper", min_length=1)  # relative: from the repo root
    length_scale: float = Field(default=1.0, gt=0)  # >1 slower, <1 faster
    sentence_silence: float = Field(default=0.2, ge=0)  # seconds between sentences


class VoiceEnrollmentSection(StrictModel):
    """Upload limits for POST /api/voice/enroll/microphone (task 11.4)."""

    max_files: int = Field(default=30, gt=0, le=200)
    max_file_mb: float = Field(default=25.0, gt=0, le=500)
    max_total_mb: float = Field(default=200.0, gt=0, le=4000)
    max_signature_kb: int = Field(default=512, gt=0, le=5120)
    # Req 6.8: 3-5 minutes of audio for instant cloning.
    min_total_seconds: float = Field(default=180.0, ge=0, le=7200)


class VoiceVerificationSection(StrictModel):
    """Live random-phrase verification before a cloned voice goes active (Req 11.2).

    Needs faster-whisper (ASR) and resemblyzer (speaker similarity) from
    requirements-voice.txt; without them verification fails closed (HTTP 503).
    """

    # Normalized word error rate of the ASR transcript against the phrase.
    max_wer: float = Field(default=0.25, ge=0.0, le=1.0)
    # Cosine similarity (resemblyzer, 0-1) between the live clip and the enrollment samples.
    # Same scale as voice.quality.min_speaker_similarity; 0.75 matches the upload speaker check.
    min_similarity: float = Field(default=0.75, ge=0.0, le=1.0)
    challenge_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    max_attempts: int = Field(default=3, ge=1, le=10)  # per challenge
    # How a self-enrolled voice (enrolling user = speaker) is activated:
    # "attestation": the speaker ticks "This is my own voice and I have the right to clone it"
    #   (POST /api/voice/profiles/{id}/attest or attest_own_voice on enrollment); live verification
    #   stays available. "live": only the random-phrase check activates a voice.
    # Enrolling another person's voice always needs live verification, in both modes.
    mode: Literal["attestation", "live"] = "attestation"


class VoiceSection(StrictModel):
    default_provider: VoiceProvider
    alternate_provider: VoiceProvider
    # Narration fallback order (Req 17.12): cloned voice -> alternate provider -> stock voice.
    fallback_chain: list[FallbackStep] = Field(min_length=1)
    warn_on_fallback: bool = True
    quality: VoiceQuality = Field(default_factory=VoiceQuality)
    elevenlabs: ElevenLabsSection = Field(default_factory=ElevenLabsSection)
    xtts: XTTSSection = Field(default_factory=XTTSSection)
    piper: PiperSection = Field(default_factory=PiperSection)
    # Registry name used for cloning/synthesis (luim.voice_engine.providers.registry).
    # None -> default_provider. dev/test profiles set "fake" (offline, no API key).
    engine_provider: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    # Runs WITHOUT a voice profile: True fails EXECUTE when the stock voice is unusable;
    # False skips narration with a warning. A run that names a profile always fails
    # EXECUTE when that profile is unusable (bugfix 2.21), whatever this says.
    required: bool = False
    # Voice profile id used by new runs that do not name one (CLI --voice-profile / API
    # voice_profile_id). None (or "" / "stock"): the stock voice. The profile must still be
    # active with consent covering narration, else the run stops before rendering (never the stock voice).
    default_profile_id: str | None = Field(default=None, max_length=64)
    narration: VoiceNarrationSection = Field(default_factory=VoiceNarrationSection)
    stock_voice: StockVoiceSection = Field(default_factory=StockVoiceSection)
    enrollment: VoiceEnrollmentSection = Field(default_factory=VoiceEnrollmentSection)
    verification: VoiceVerificationSection = Field(default_factory=VoiceVerificationSection)

    @property
    def engine(self) -> str:
        """The provider registry name actually used for cloning and synthesis."""
        return self.engine_provider or self.default_provider

    @field_validator("fallback_chain")
    @classmethod
    def _unique(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("fallback_chain entries must be unique")
        return v

    @field_validator("default_profile_id", mode="before")
    @classmethod
    def _default_profile(cls, v: object) -> object:
        # LUIM__VOICE__DEFAULT_PROFILE_ID is parsed as YAML: keep ids as strings; "" / "stock" = none.
        if v is None:
            return None
        text = str(v).strip()
        return None if text.lower() in ("", "stock", "none", "null") else text

    @model_validator(mode="after")
    def _distinct_alternate(self) -> VoiceSection:
        if "alternate_provider" in self.fallback_chain and self.alternate_provider == self.default_provider:
            raise ValueError("alternate_provider must differ from default_provider")
        return self


# ---------------------------------------------------------------------- video

_RESOLUTION = re.compile(r"^(\d{2,5})x(\d{2,5})$")


class VideoAudio(StrictModel):
    codec: str = "aac"
    bitrate: str = Field(default="192k", pattern=r"^\d+k$")
    target_lufs: float = Field(default=-16.0, ge=-70.0, le=0.0)


class VideoCaptions(StrictModel):
    enabled: bool = True
    font: str = "Arial"
    size: int = Field(default=24, gt=0)
    position: Literal["bottom", "top"] = "bottom"
    # Task 19.3: also burn the captions into the picture (the .vtt sidecar is always written).
    burn_in: bool = False


class VideoBackgrounds(StrictModel):
    """Slide backgrounds (``luim.video_pipeline.slides``).

    mode: ``auto`` = photos from ``dir/<theme>/`` (else ``dir/any/``) when any
    exist, otherwise a brand-colour gradient; ``image`` = photos (gradient with
    a warning when none exist); ``gradient``; ``solid`` = flat theme colour.
    """

    mode: Literal["auto", "image", "gradient", "solid"] = "auto"
    dir: str = "assets/backgrounds"  # relative to the repo root
    overlay_opacity: float = Field(default=0.55, ge=0.0, le=1.0)  # theme-colour wash over photos
    blur_radius: float = Field(default=6.0, ge=0.0, le=50.0)  # Gaussian blur of photos (px)
    vary_per_slide: bool = True  # False: one background per lesson


class VideoAnimation(StrictModel):
    """Animated slides for run param ``children_animation`` (``luim.video_pipeline.animation``).

    fps: frame clock of the logo animation and the slide motion (capped at ``video.fps``).
    max_frames_per_slide: most PNG frames one slide renders. An animated GIF logo with more
    frames than this is sampled evenly down to it.
    max_total_frames: most PNG frames one lesson renders. Animated slides share it evenly.
    """

    fps: int = Field(default=12, gt=0, le=60)
    max_frames_per_slide: int = Field(default=120, ge=2, le=3600)
    max_total_frames: int = Field(default=3600, ge=2, le=200_000)


class VideoDemo(StrictModel):
    """Presentation of recorded demos (``luim.video_pipeline.demo_render``).

    Render-time only: the recorded commands and output never change, only their
    pacing, framing, zoom and styling. Changing these re-renders videos but never
    re-records demos.
    """

    typing_cps: float = Field(default=14.0, gt=0, le=200)  # typed characters per second
    pause_before_command_s: float = Field(default=0.5, ge=0, le=10)  # prompt shown, before typing
    pause_after_command_s: float = Field(default=0.8, ge=0, le=10)  # Enter pressed, before output
    pause_after_output_s: float = Field(default=1.5, ge=0, le=30)  # output shown, before next prompt
    pause_per_output_line_s: float = Field(default=0.04, ge=0, le=1)  # extra reading time per output line
    max_pause_after_output_s: float = Field(default=4.0, ge=0, le=60)
    # Pacing may be compressed / stretched to fit the narration of the shot (never cut narration).
    min_pace_scale: float = Field(default=0.5, gt=0, le=1)  # fastest: 2x the configured pace
    max_pace_stretch: float = Field(default=1.5, ge=1, le=4)  # slowest; the rest is a held last frame
    min_font_px: int = Field(default=30, ge=12, le=72)  # terminal text height at 1080p (zoom / crop)
    layout: Literal["split", "full"] = "split"  # split: terminal 70% + concept side panel
    prompt: str = Field(default="user@sandbox:~/workspace$ ", min_length=1, max_length=80)
    zoom: bool = True  # browser demos: zoom to the element interacted with, with a callout box


class VideoSection(StrictModel):
    resolution: str = "1920x1080"
    fps: int = Field(default=30, gt=0, le=120)
    codec: str = "libx264"
    preset: X264Preset = "medium"
    crf: int = Field(default=23, ge=0, le=51)
    audio: VideoAudio = Field(default_factory=VideoAudio)
    captions: VideoCaptions = Field(default_factory=VideoCaptions)
    # Task 19 (video pipeline). ffmpeg_path: explicit binary, else ffmpeg on PATH.
    ffmpeg_path: str | None = None
    # Generative / avatar clips (Req 13.5). Off: generated_video shots render as slides.
    generative_enabled: bool = False
    # Optional licensed background music file (looped, ducked under narration). None: no music.
    music_path: str | None = None
    music_volume: float = Field(default=0.25, ge=0.0, le=1.0)
    backgrounds: VideoBackgrounds = Field(default_factory=VideoBackgrounds)
    # Children animation (run param children_animation): logo / motion frame budget.
    animation: VideoAnimation = Field(default_factory=VideoAnimation)
    # Technical lessons: share of the lesson duration that must be screen_capture demo shots
    # (narrate-over-demo, Req 30.1). Run param demo_emphasis (demo_heavy / balanced 0.35 / off 0) overrides it.
    demo_ratio_target: Annotated[float, bounded("video.demo_ratio_target", 0.0, 0.95)] = 0.7
    # A demo command / browser action that runs longer than this falls back to a diagram (Req 30.6).
    demo_step_timeout_s: Annotated[float, bounded("video.demo_step_timeout_s", 5, 600, unit=" s")] = 60.0
    demo: VideoDemo = Field(default_factory=VideoDemo)

    @field_validator("resolution")
    @classmethod
    def _resolution(cls, v: str) -> str:
        m = _RESOLUTION.match(v)
        if not m or int(m.group(1)) <= 0 or int(m.group(2)) <= 0:
            raise ValueError("resolution must look like WIDTHxHEIGHT, e.g. 1920x1080")
        return v

    @property
    def width(self) -> int:
        return int(self.resolution.split("x")[0])

    @property
    def height(self) -> int:
        return int(self.resolution.split("x")[1])


# `video.demo.*` hold durations: each one is a span with no new terminal content, so each must
# fit inside visuals.max_static_interval_s (Req 29.11). Upper bounds match VideoDemo.
DEMO_HOLD_MAX_S: dict[str, float] = {
    "pause_before_command_s": 10.0,
    "pause_after_command_s": 10.0,
    "pause_after_output_s": 30.0,
    "max_pause_after_output_s": 60.0,
}


# --------------------------------------------------------------------- pacing

PaceProfileName = Literal["standard", "slow"]
PACE_PROFILES: tuple[str, ...] = ("standard", "slow")
DEFAULT_PACE_PROFILE: PaceProfileName = "slow"


def _pace_profile(value: object) -> object:
    # Req 1.1: no profile configured -> slow. Req 1.8: anything else is refused by name.
    if value is None:
        return DEFAULT_PACE_PROFILE
    if value not in PACE_PROFILES:
        raise PydanticCustomError(
            "config_choice", f"pacing.profile must be one of: {', '.join(PACE_PROFILES)}"
        )
    return value


def _o(key: str, lo: float, hi: float, **kw: object) -> BeforeValidator:
    return bounded(f"pacing.overrides.{key}", lo, hi, optional=True, **kw)  # type: ignore[arg-type]


class PacingDemoOverrides(StrictModel):
    """``video.demo.*`` typing and hold values replaced for the active Pace_Profile (Req 2.5)."""

    typing_cps: Annotated[float | None, _o("demo.typing_cps", 0, 200, lo_exclusive=True)] = None
    pause_before_command_s: Annotated[float | None, _o("demo.pause_before_command_s", 0, 10, unit=" s")] = None
    pause_after_command_s: Annotated[float | None, _o("demo.pause_after_command_s", 0, 10, unit=" s")] = None
    pause_after_output_s: Annotated[float | None, _o("demo.pause_after_output_s", 0, 30, unit=" s")] = None
    pause_per_output_line_s: Annotated[float | None, _o("demo.pause_per_output_line_s", 0, 1, unit=" s")] = None
    max_pause_after_output_s: Annotated[float | None, _o("demo.max_pause_after_output_s", 0, 60, unit=" s")] = None


class PacingOverrides(StrictModel):
    """Individual pacing keys. A set key replaces the preset value for that key only (Req 1.9, 2.1).

    None: use the active preset's value (presets: ``luim.pacing.profile.PRESETS``).
    """

    speaking_rate_wpm: Annotated[int | None, _o("speaking_rate_wpm", 90, 180, unit=" wpm", integer=True)] = None
    elevenlabs_speed: Annotated[float | None, _o("elevenlabs_speed", 0.70, 1.20)] = None
    elevenlabs_stability: Annotated[float | None, _o("elevenlabs_stability", 0.0, 1.0)] = None
    piper_length_scale: Annotated[float | None, _o("piper_length_scale", 0.50, 2.00)] = None
    piper_sentence_silence: Annotated[float | None, _o("piper_sentence_silence", 0.0, 3.0, unit=" s")] = None
    sentence_pause_s: Annotated[float | None, _o("sentence_pause_s", 0.0, 2.0, unit=" s")] = None
    section_pause_s: Annotated[float | None, _o("section_pause_s", 0.0, 5.0, unit=" s")] = None
    min_slide_dwell_s: Annotated[float | None, _o("min_slide_dwell_s", 1, 15, unit=" s")] = None
    reading_s_per_word: Annotated[float | None, _o("reading_s_per_word", 0.0, 1.0, unit=" s")] = None
    rate_tolerance_pct: Annotated[float | None, _o("rate_tolerance_pct", 1, 30, unit="%")] = None
    demo: PacingDemoOverrides = Field(default_factory=PacingDemoOverrides)

    @field_validator("demo", mode="before")
    @classmethod
    def _demo_null(cls, v: object) -> object:
        return {} if v is None else v


class PacingSection(StrictModel):
    """Lecture pacing (Req 1-3): a named preset plus per-key overrides."""

    profile: Annotated[PaceProfileName, BeforeValidator(_pace_profile)] = DEFAULT_PACE_PROFILE
    overrides: PacingOverrides = Field(default_factory=PacingOverrides)

    @field_validator("overrides", mode="before")
    @classmethod
    def _overrides_null(cls, v: object) -> object:
        return {} if v is None else v


# -------------------------------------------------------------------- visuals


class VisualsSection(StrictModel):
    """Visual-rich lectures (Req 29-32)."""

    # Generation pipeline switch (task 18.17): narration with sentence / word timings, Visual_Planner,
    # Diagram_Renderer, timeline compositor, Visual_Gate and revision in the videos stage.
    # Off: the slide-based Video Producer, exactly as before.
    enabled: bool = False
    # Narrated sentences per Explanation_Beat (Req 29.1).
    max_sentences_per_beat: Annotated[
        int, bounded("visuals.max_sentences_per_beat", 1, 5, integer=True)
    ] = 3
    # Longest span with no change in the Visual_Region (Req 29.5); video.demo holds must fit in it.
    max_static_interval_s: Annotated[float, bounded("visuals.max_static_interval_s", 2, 20, unit=" s")] = 6.0
    # Bottom share of the frame kept free of Visual elements for captions (Req 31.15).
    caption_safe_area_pct: Annotated[float, bounded("visuals.caption_safe_area_pct", 10, 25, unit="%")] = 15.0
    # Cuts / cross-fades (<= 300 ms) instead of slide-in, zoom, pan and Ken Burns motion (Req 31.16).
    reduced_motion: bool = False
    # Visual_Gate re-plan + re-render attempts per lesson (Req 32.5, 32.14).
    max_revise_attempts: Annotated[int, bounded("visuals.max_revise_attempts", 0, 5, integer=True)] = 2


# -------------------------------------------------------------------- sandbox


class SandboxSection(StrictModel):
    cpu_limit: float = Field(default=1.0, gt=0, le=64)
    memory_mb: int = Field(default=2048, gt=0)
    disk_mb: int = Field(default=4096, gt=0)
    ttl_seconds: int = Field(default=3600, gt=0)
    network_enabled: bool = False  # master switch: a spec may only request egress when true
    max_concurrent: int = Field(default=2, gt=0)
    pids_limit: int = Field(default=256, gt=0)
    # Docker-in-Docker needs a *privileged* daemon container. Off by default:
    # turning it on is a security tradeoff (see luim/sandbox/manager.py).
    allow_dind: bool = False
    # Explicit acknowledgement that this host is a dedicated, disposable sandbox
    # host. Strict (prod) checks refuse allow_dind unless this is also true.
    dind_dedicated_host: bool = False
    # How long a dind sandbox waits for the inner dockerd to answer `docker info`.
    dind_ready_timeout_seconds: float = Field(default=30.0, gt=0, le=600)
    # Install lessons (DemoPlan.sandbox_kind == "install"): the only hosts a clean install
    # sandbox may reach (official package hosts, e.g. download.docker.com, archive.ubuntu.com).
    # Empty (default) = install lessons are blocked with a named reason, never recorded in a
    # sandbox where the tool is already installed. The sandbox manager has no per-host egress
    # filter: a non-empty list also needs network_enabled and host-level egress filtering.
    install_egress_allowlist: list[str] = Field(default_factory=list)

    @field_validator("install_egress_allowlist")
    @classmethod
    def _hosts(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for raw in value:
            host = str(raw).strip().lower()
            if not _HOSTNAME.fullmatch(host):
                raise ValueError(f"sandbox.install_egress_allowlist: {raw!r} is not a host name (no scheme, path or *)")
            if host not in out:
                out.append(host)
        return out


_HOSTNAME = re.compile(r"(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


# ---------------------------------------------------------- budget and modes


class BudgetSection(StrictModel):
    per_run_ceiling_usd: float = Field(gt=0)
    require_estimate: bool = True
    warn_at_fraction: float = Field(default=0.8, gt=0.0, le=1.0)


class ModesSection(StrictModel):
    default: Mode = "review"
    allowed: list[Mode] = Field(default_factory=lambda: ["auto", "review", "plan-only"], min_length=1)

    @model_validator(mode="after")
    def _default_allowed(self) -> ModesSection:
        if len(set(self.allowed)) != len(self.allowed):
            raise ValueError("modes.allowed entries must be unique")
        if self.default not in self.allowed:
            raise ValueError(f"modes.default {self.default!r} is not in modes.allowed")
        return self


# --------------------------------------------------------------- orchestrator


class OrchestratorSection(StrictModel):
    parallel_tasks: int = Field(default=4, gt=0)
    timeout_per_task_seconds: int = Field(default=3600, gt=0)
    max_retries: int = Field(default=3, ge=0, le=10)
    checkpoint_frequency_seconds: int = Field(default=300, gt=0)
    max_clarifying_questions: int = Field(default=1, ge=0)
    required_gates: list[str] = Field(
        default_factory=lambda: ["coverage", "accuracy", "voice_fidelity", "accessibility"]
    )


# -------------------------------------------------------------------- scripts


class ScriptsSection(StrictModel):
    """Lesson script generation (tasks 9.2 / 9.3)."""

    # celery: one Celery task per lesson on the redis.url broker; local: in-process asyncio.
    executor: Literal["celery", "local"] = "local"
    # celery executor only: use the local executor when Redis or a worker is unreachable.
    fallback_to_local: bool = True
    # Lessons in flight at once; None -> orchestrator.parallel_tasks.
    concurrency: int | None = Field(default=None, gt=0, le=64)
    max_retries: int = Field(default=2, ge=0, le=10)  # per lesson, after the first attempt
    task_timeout_seconds: int = Field(default=900, gt=0)
    words_per_minute: float = Field(default=150, ge=60, le=300)  # narration pace for timestamps
    min_section_seconds: float = Field(default=3.0, ge=0.5, le=120)
    retrieval_k: int = Field(default=8, gt=0, le=50)  # research snippets per lesson
    # Rewrite technical scripts that were not written under the current demo policy
    # (video.demo_ratio_target) even when their lesson fingerprint matches. Same as the
    # run param force_scripts. Scripts already written under the policy are kept.
    force_scripts: bool = False


# -------------------------------------------------------------------- secrets


class SecretsSection(StrictModel):
    """Populated only from env / .env. Never from YAML."""

    anthropic_api_key: SecretStr | None = None
    # Sent as the anthropic-workspace-id header on Anthropic calls. Required when the key is not
    # workspace-scoped; unset (None) sends no header.
    anthropic_workspace_id: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    azure_api_key: SecretStr | None = None
    elevenlabs_api_key: SecretStr | None = None
    cartesia_api_key: SecretStr | None = None
    brave_search_api_key: SecretStr | None = None
    s3_access_key: SecretStr | None = None
    s3_secret_key: SecretStr | None = None
    secret_key: SecretStr | None = None
    replicate_api_token: SecretStr | None = None  # image generation (task 20.1); optional
    ddi_signing_key: SecretStr | None = None  # signed URLs for published assets (task 26.2)
    ddi_webhook_secret: SecretStr | None = None  # HMAC header for publish webhooks (task 26.3)
    slack_webhook_url: SecretStr | None = None  # Slack incoming webhook (task 26.3)
    jwt_secret: SecretStr | None = None  # HS256 key for API tokens (task 28.2); required in prod
    # Paid access platform (paid-access-security-and-assistant). Required ones are checked
    # by luim.security.secrets_check in the prod profile.
    stripe_secret_key: SecretStr | None = None  # required in prod while billing.provider is stripe
    stripe_webhook_secret: SecretStr | None = None  # Stripe-Signature verification; same rule
    smtp_username: SecretStr | None = None  # email.smtp_host login (optional: IP-authenticated relays)
    smtp_password: SecretStr | None = None
    ddi_data_kek: SecretStr | None = None  # key-encryption key for PII / voice data; >= 32 chars in prod
    ddi_index_key: SecretStr | None = None  # HMAC key for blind indexes (email lookup); >= 32 chars in prod
    bootstrap_admin_password: SecretStr | None = None  # optional, with auth.bootstrap_admin_email
    assistant_eval_api_key: SecretStr | None = None  # optional, CI live adversarial Assistant runs


# ----------------------------------------------------------------------- image


class ImageSection(StrictModel):
    """Thumbnail art generation (tasks 20.1 / 20.2). Token: REPLICATE_API_TOKEN (secrets only)."""

    provider: Literal["replicate", "placeholder"] = "replicate"  # replicate falls back without a token
    model: str = Field(default="black-forest-labs/flux-schnell", min_length=1)
    models: dict[str, str] = Field(
        default_factory=lambda: {
            "flux-schnell": "black-forest-labs/flux-schnell",
            "sdxl": "stability-ai/sdxl",
        }
    )
    base_url: str = "https://api.replicate.com/v1"
    timeout_seconds: float = Field(default=120, gt=0, le=1800)  # whole prediction (create + poll)
    poll_interval_seconds: float = Field(default=1.0, gt=0, le=60)
    max_poll_interval_seconds: float = Field(default=8.0, gt=0, le=120)
    max_download_bytes: int = Field(default=20_000_000, gt=0)
    cost_per_image_usd: float = Field(default=0.003, ge=0)
    max_cost_usd: float = Field(default=2.0, ge=0)  # per course batch
    concurrency: int = Field(default=3, gt=0, le=16)


# ------------------------------------------------------------------------- rag


class RagSection(StrictModel):
    """RAG store over research and course content (task 23; Req 4.7). Key: OPENAI_API_KEY."""

    enabled: bool = False  # off -> lexical BM25 retrieval over the research artifacts
    embedder: Literal["litellm", "hashing"] = "litellm"  # hashing: offline, deterministic
    embedding_provider: LLMProvider = "openai"
    embedding_model: str = Field(default="text-embedding-3-small", min_length=1)
    embedding_dim: int = Field(default=1536, gt=0)  # must match documents.embedding (migration 0001)
    chunk_tokens: int = Field(default=500, ge=50, le=8000)
    chunk_overlap_tokens: int = Field(default=50, ge=0, le=2000)
    embed_batch_size: int = Field(default=64, gt=0, le=2048)
    reranker: Literal["auto", "cross_encoder", "rrf", "none"] = "auto"  # auto: cross-encoder if installed
    cross_encoder_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    candidate_multiplier: int = Field(default=4, ge=1, le=20)  # vector candidates = k * this


# --------------------------------------------------------------------- publish


class PublishSection(StrictModel):
    """DELIVER phase (task 26). Secrets: LUIM_SIGNING_KEY, LUIM_WEBHOOK_SECRET, SLACK_WEBHOOK_URL."""

    prefix: str = Field(default="published", min_length=1)  # published/<slug>/<version>/
    signed_url_base: str = "/files"  # local signed URLs: <base>/<key>?expires=..&sig=..
    signed_url_ttl_seconds: int = Field(default=7 * 24 * 3600, gt=0, le=365 * 24 * 3600)
    notifier: Literal["log", "webhook", "slack"] = "log"
    webhook_url: str | None = None
    webhook_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    # DELIVER phase (orchestrator): when the QA report does not allow publishing,
    # publish a marked draft instead of refusing (task 24.4 integration).
    auto_draft: bool = False


# --------------------------------------------------------------------- execute

ExecuteStage = Literal[
    "sandboxes", "demos", "videos", "thumbnails", "assessments", "practice_exam", "widgets"
]
EXECUTE_STAGES: tuple[str, ...] = (
    "sandboxes", "demos", "videos", "thumbnails", "assessments", "practice_exam", "widgets"
)


class PracticeExamSection(StrictModel):
    """Certification practice exam (run param ``certification.enabled``): question banks and the exam."""

    bank_questions_per_season: int = Field(default=12, ge=1, le=60)  # questions written per season
    question_count: int = Field(default=20, ge=1, le=200)  # questions in the practice exam
    pass_mark: float = Field(default=0.75, gt=0, le=1)  # share of points needed to pass


class ExecuteSection(StrictModel):
    """Optional EXECUTE stages run after scripts + narration (task 24.4 integration)."""

    stages: list[ExecuteStage] = Field(default_factory=lambda: list(EXECUTE_STAGES))
    fail_on_stage_error: bool = False  # true: a failed stage fails the EXECUTE phase
    # true: ignore every fingerprint cache (sandboxes, assessments, widgets, thumbnails,
    # QA accuracy reviews) and regenerate, paying for the LLM / image calls again.
    force_regenerate: bool = False
    practice_exam: PracticeExamSection = Field(default_factory=PracticeExamSection)


# -------------------------------------------------------------------------- qa


class QAAutoReviseSection(StrictModel):
    """VERIFY: rewrite shots flagged by the accuracy review, re-narrate, re-run QA."""

    enabled: bool = True
    max_rounds: int = Field(default=1, ge=0, le=5)
    max_cost_usd: float | None = Field(default=None, ge=0)  # None: only the run budget limits it


class QASection(StrictModel):
    """VERIFY phase (QA Critic)."""

    auto_revise: QAAutoReviseSection = Field(default_factory=QAAutoReviseSection)


# ------------------------------------------------------------------------- api


class ApiAuthSection(StrictModel):
    """JWT auth for the web API (task 28.2). Key: JWT_SECRET (secrets only)."""

    # True: every request acts as a local admin. Development only; logged loudly; refused in prod.
    disabled: bool = False
    access_token_minutes: int = Field(default=15, gt=0, le=24 * 60)
    refresh_token_days: int = Field(default=7, gt=0, le=90)
    login_rate_limit: int = Field(default=5, gt=0, le=1000)  # attempts per IP per window
    login_rate_window_seconds: int = Field(default=60, gt=0, le=3600)


class ApiSection(StrictModel):
    """Web API settings (task 28)."""

    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    auth: ApiAuthSection = Field(default_factory=ApiAuthSection)
    ws_poll_interval_seconds: float = Field(default=1.0, gt=0, le=60)


# ===================================================== paid access platform
# Sections below follow the design "Configuration schema additions" block
# (paid-access-security-and-assistant). Values marked OPERATOR have no default;
# AppConfig.operator_problems() names each missing one and the prod profile
# refuses to start until they are set (dev stubs: config/profiles/dev.yaml).


# ------------------------------------------------------------------------ auth


class BreachCheckSection(StrictModel):
    """k-anonymity breached-password range query (Req 17.2, 17.11). Fails open on timeout."""

    enabled: bool = True
    timeout_s: Annotated[float, bounded("auth.breach_check.timeout_s", 0.5, 30, unit=" s")] = 3.0


class AuthSessionSection(StrictModel):
    """Session lifetimes (Req 18). Refresh tokens live at most 7 days (Req 16.6, 18.10)."""

    access_minutes: Annotated[int, bounded("auth.session.access_minutes", 1, 60, integer=True)] = 15
    absolute_days: Annotated[int, bounded("auth.session.absolute_days", 1, 7, integer=True)] = 7
    idle_hours: Annotated[int, bounded("auth.session.idle_hours", 1, 168, unit=" h", integer=True)] = 24


class AuthSection(StrictModel):
    """Auth_Service (Req 5, 6, 17, 18)."""

    # Optional OPERATOR: with the BOOTSTRAP_ADMIN_PASSWORD secret, creates the first Admin at startup.
    bootstrap_admin_email: Annotated[str | None, email_address("auth.bootstrap_admin_email")] = None
    verification_ttl_hours: Annotated[
        int, bounded("auth.verification_ttl_hours", 1, 168, unit=" h", integer=True)
    ] = 24
    reset_ttl_minutes: Annotated[int, bounded("auth.reset_ttl_minutes", 5, 1440, integer=True)] = 60
    # Verification resend / password reset mails per address and per IP, rolling 60 min (Req 6.5).
    mail_rate_limit_per_hour: Annotated[int, bounded("auth.mail_rate_limit_per_hour", 1, 20, integer=True)] = 5
    # Sign-in, sign-up, MFA and reset requests per IP per endpoint per 60 s (Req 17.7).
    endpoint_rate_limit_per_minute: Annotated[
        int, bounded("auth.endpoint_rate_limit_per_minute", 1, 1000, integer=True)
    ] = 10
    # Failed sign-ins within 15 minutes before a 15-minute lock (Req 17.6).
    lockout_threshold: Annotated[int, bounded("auth.lockout_threshold", 3, 20, integer=True)] = 5
    breach_check: BreachCheckSection = Field(default_factory=BreachCheckSection)
    session: AuthSessionSection = Field(default_factory=AuthSessionSection)


# ---------------------------------------------------------------------- access


class AccessSection(StrictModel):
    """Access_Gate (Req 7)."""

    # Lifetime of a signed URL for one stored course file (Req 7.6).
    signed_url_ttl_minutes: Annotated[int, bounded("access.signed_url_ttl_minutes", 1, 60, integer=True)] = 10


# ----------------------------------------------------------------------- email


class EmailSection(StrictModel):
    """Outgoing mail and the explicit no-mail readiness plan.

    SMTP credentials are server-only values from :class:`SecretsSection`. A
    production deployment may omit SMTP only when an operator has enabled the
    no-mail plan and supplied its written approval/documentation. That plan is
    deliberately a configuration escape hatch, not a source of verification
    links: the no-mail sink never emits message bodies or tokens.
    """

    smtp_host: str | None = Field(default=None, min_length=1, max_length=253)
    smtp_port: Annotated[int | None, bounded("email.smtp_port", 1, 65535, integer=True, optional=True)] = None
    from_address: Annotated[str | None, email_address("email.from_address")] = None
    # SMTP relays using username/password must opt in explicitly. IP-authenticated
    # relays remain supported when both credentials are absent.
    smtp_auth_required: bool = False
    # True only with an operator-approved written local/no-mail verification plan.
    no_mail_plan_approved: bool = False
    no_mail_plan_documentation: str | None = Field(default=None, min_length=1, max_length=2000)
    # True: STARTTLS (or implicit TLS on 465) is required. False lets a local catcher such as Mailpit
    # receive mail without TLS. Development only; strict checks refuse it for configured SMTP in prod.
    require_tls: bool = True


# --------------------------------------------------------------------- billing

BillingProvider = Literal["stripe", "fake"]


class MonthlyCapsSection(StrictModel):
    """Generation cost caps per UTC calendar month (Req 11.6). OPERATOR: an unset cap refuses runs."""

    per_user: Annotated[
        Decimal | None, money("billing.monthly_caps_usd.per_user", 0, 100000, optional=True)
    ] = None
    platform: Annotated[
        Decimal | None, money("billing.monthly_caps_usd.platform", 0, 100000, optional=True)
    ] = None


class BillingSection(StrictModel):
    """Billing_Service (Req 8, 9, 11). Secrets: STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET."""

    # fake: offline client for development and tests only; refused in prod (strict checks).
    provider: BillingProvider = "stripe"
    # OPERATOR: USD per Credit; estimates convert as ceil(usd / usd_per_credit) (Req 11.1).
    usd_per_credit: Annotated[
        Decimal | None, money("billing.usd_per_credit", 0, 100000, optional=True, lo_exclusive=True)
    ] = None
    monthly_caps_usd: MonthlyCapsSection = Field(default_factory=MonthlyCapsSection)
    # Accepted age of a webhook event timestamp (Req 9.1).
    webhook_tolerance_s: Annotated[int, bounded("billing.webhook_tolerance_s", 60, 600, unit=" s", integer=True)] = 300
    # Payment_Provider response time limit when creating a checkout session (Req 8.9).
    checkout_timeout_s: Annotated[float, bounded("billing.checkout_timeout_s", 1, 60, unit=" s")] = 10.0
    # A paused Program_Builder run is cancelled when not approved within this window (Req 11.10).
    run_approval_window_hours: Annotated[
        int, bounded("billing.run_approval_window_hours", 1, 168, unit=" h", integer=True)
    ] = 24
    # OPERATOR: [{id, type, name, price, currency, period_months?, credits?, course_slug?}].
    # Kept as raw entries on purpose: an invalid Plan is left off the pricing page instead of
    # stopping the Platform (Req 8.1), so per-entry validation lives in luim.billing.plans.
    # None: not configured (refused in prod). []: configured with no Plans (Req 8.2 message).
    plans: list[dict[str, Any]] | None = None
    # Checkout success / cancel URLs are derived from app.public_base_url.


# ------------------------------------------------------------------- assistant

AssistantActionId = Literal[
    "open_pricing",
    "open_catalogue",
    "start_new_program",
    "open_my_courses",
    "open_voice_studio",
    "open_privacy_settings",
    "contact_support",
]
ASSISTANT_ACTIONS: tuple[str, ...] = (
    "open_pricing",
    "open_catalogue",
    "start_new_program",
    "open_my_courses",
    "open_voice_studio",
    "open_privacy_settings",
    "contact_support",
)


class AssistantRateLimits(StrictModel):
    """Messages per rolling 60 s and per UTC day (Req 27.1)."""

    user_per_min: Annotated[int, bounded("assistant.rate_limits.user_per_min", 1, 10000, integer=True)] = 10
    user_per_day: Annotated[int, bounded("assistant.rate_limits.user_per_day", 1, 1000000, integer=True)] = 200
    anon_per_min: Annotated[int, bounded("assistant.rate_limits.anon_per_min", 1, 10000, integer=True)] = 5
    anon_per_day: Annotated[int, bounded("assistant.rate_limits.anon_per_day", 1, 1000000, integer=True)] = 50


class AssistantCaps(StrictModel):
    """USD cost caps checked before each LLM call (Req 27.2). 0.00 disables LLM calls for that scope."""

    user_day: Annotated[Decimal, money("assistant.caps_usd.user_day", 0, 100000)] = Decimal("0.50")
    anon_ip_day: Annotated[Decimal, money("assistant.caps_usd.anon_ip_day", 0, 100000)] = Decimal("0.10")
    platform_month: Annotated[Decimal, money("assistant.caps_usd.platform_month", 0, 100000)] = Decimal("100.00")


class AssistantSupport(StrictModel):
    """Support_Handoff (Req 27.7). OPERATOR: email."""

    email: Annotated[str | None, email_address("assistant.support.email")] = None
    form_enabled: bool = True


class AssistantSection(StrictModel):
    """Platform Assistant (Req 24-27)."""

    enabled: bool = True
    # Accepted message length after trimming (Req 26.5).
    max_message_chars: Annotated[int, bounded("assistant.max_message_chars", 100, 10000, integer=True)] = 2000
    max_actions: Annotated[int, bounded("assistant.max_actions", 1, 10, integer=True)] = 3
    # Allowlisted navigation actions (Req 25.4).
    actions: list[AssistantActionId] = Field(default_factory=lambda: list(ASSISTANT_ACTIONS), min_length=1)
    rate_limits: AssistantRateLimits = Field(default_factory=AssistantRateLimits)
    caps_usd: AssistantCaps = Field(default_factory=AssistantCaps)
    # Knowledge_Base markdown (relative: from the repo root). Content is OPERATOR-supplied.
    knowledge_base_dir: str = Field(default="knowledge_base", min_length=1)
    support: AssistantSupport = Field(default_factory=AssistantSupport)

    @field_validator("actions")
    @classmethod
    def _unique_actions(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("assistant.actions entries must be unique")
        return v

    def knowledge_base_path(self, root: Path = REPO_ROOT) -> Path:
        path = Path(self.knowledge_base_dir)
        return path if path.is_absolute() else root / path


def has_knowledge_base_content(directory: Path) -> bool:
    """True when ``directory`` holds at least one ``*.md`` entry other than README.md."""
    if not directory.is_dir():
        return False
    return any(p.is_file() and p.name.lower() != "readme.md" for p in directory.glob("*.md"))


# ------------------------------------------------------------------- retention

RAW_VOICE_AFTER_MODEL = "after_model_built"


def _hours(key: str, *, optional: bool = False) -> BeforeValidator:
    return bounded(f"retention.{key}", 1, 87600, unit=" h", integer=True, optional=optional)


_RAW_VOICE_HOURS = _hours("raw_voice_uploads").func


def _raw_voice_retention(value: object) -> object:
    # Parent Req 11.15: raw uploads are deleted once the voice model is built unless the
    # lecturer opts to keep them; a whole number of hours sets a fixed period instead.
    if value == RAW_VOICE_AFTER_MODEL:
        return value
    try:
        return _RAW_VOICE_HOURS(value)
    except PydanticCustomError:
        raise PydanticCustomError(
            "config_range",
            f"retention.raw_voice_uploads must be {RAW_VOICE_AFTER_MODEL} or a whole number "
            "from 1 h to 87600 h inclusive",
        ) from None


class RetentionSection(StrictModel):
    """Retention_Policy per PII category, whole hours 1..87600 (Req 22.1)."""

    unverified_accounts: Annotated[int, _hours("unverified_accounts")] = 168  # 7 days
    assistant_conversations: Annotated[int, _hours("assistant_conversations")] = 720  # 30 days
    ratelimit_ip: Annotated[int, _hours("ratelimit_ip")] = 24
    audit_log: Annotated[int, _hours("audit_log")] = 8760  # 1 year
    # OPERATOR: legal retention period for financial records (Req 21.3, 22.3).
    financial_records: Annotated[int | None, _hours("financial_records", optional=True)] = None
    raw_voice_uploads: Annotated[
        Literal["after_model_built"] | int, BeforeValidator(_raw_voice_retention)
    ] = RAW_VOICE_AFTER_MODEL
    # Payment_Provider webhook payloads (customer and subscription ids), whole hours from receipt.
    # Proposed default; the operator confirms it.
    webhook_events: Annotated[int, _hours("webhook_events")] = 2160  # 90 days
    # Support_Handoff messages, whole hours from the last update. Proposed default; the operator confirms it.
    support_messages: Annotated[int, _hours("support_messages")] = 8760  # 1 year
    # Voice embeddings last until the voice profile is revoked or the account is deleted (Req 21.2).
    voice_embeddings: Literal["until_revoked"] = "until_revoked"


# ----------------------------------------------------------------------- legal

LegalDocumentType = Literal["terms", "privacy", "cookies"]
LEGAL_DOCUMENT_TYPES: tuple[str, ...] = ("terms", "privacy", "cookies")


def _version_text(value: object) -> object:
    # YAML reads `version: 1` / `1.1` as numbers; keep the identifier as text.
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return str(value)
    return value


class LegalDocument(StrictModel):
    type: LegalDocumentType
    version: Annotated[str, BeforeValidator(_version_text)] = Field(min_length=1, max_length=64)
    effective_date: date
    path: str = Field(min_length=1)  # markdown file, relative to the repo root
    requires_reacceptance: bool = False  # Req 22.7


class LegalSection(StrictModel):
    """Terms of service, privacy policy and cookie policy (Req 5.4, 22.7-22.10). OPERATOR: documents."""

    documents: list[LegalDocument] | None = None

    @field_validator("documents")
    @classmethod
    def _unique_versions(cls, v: list[LegalDocument] | None) -> list[LegalDocument] | None:
        if v is not None:
            keys = [(d.type, d.version) for d in v]
            if len(set(keys)) != len(keys):
                raise ValueError("legal.documents may list each (type, version) only once")
        return v


# ------------------------------------------------------------------- analytics


class AnalyticsSection(StrictModel):
    """Off: no non-essential cookies and no consent banner (Req 22.4-22.6)."""

    enabled: bool = False


# ---------------------------------------------------------------------- alerts


def _threshold(key: str) -> BeforeValidator:
    return bounded(f"alerts.{key}", 1, 1000000, integer=True)


class AlertsSection(StrictModel):
    """Anomaly alert thresholds; an alert fires when the count exceeds the value (Req 23.1)."""

    failed_signins_platform_5m: Annotated[int, _threshold("failed_signins_platform_5m")] = 50
    failed_signins_account_5m: Annotated[int, _threshold("failed_signins_account_5m")] = 10
    exports_platform_1h: Annotated[int, _threshold("exports_platform_1h")] = 5
    webhook_sig_failures_15m: Annotated[int, _threshold("webhook_sig_failures_15m")] = 10


# -------------------------------------------------------------------- security

_ORIGIN_MESSAGE = (
    "security.cors_origins entries must be exact origins (http(s)://host[:port] "
    "with no path, trailing slash, wildcard or credentials)"
)
_COOKIE_SAMESITE_MESSAGE = (
    "security.cookie_samesite must be 'strict' by default; set it explicitly to 'none' "
    "only for an approved cross-site deployment"
)


def _is_origin(value: object) -> bool:
    if not isinstance(value, str) or "*" in value:
        return False
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 - raises ValueError on a bad port
    except ValueError:
        return False
    return (
        parts.scheme in ("http", "https")
        and bool(parts.hostname)
        and parts.path == ""
        and not parts.query
        and not parts.fragment
        and "@" not in parts.netloc
        and not value.endswith(("?", "#"))
    )


class SecuritySection(StrictModel):
    """Edge security (headers, CORS, body limits and cookie policy)."""

    # OPERATOR (prod): exact allowed origins. Never '*'. A trailing slash is normalized away.
    cors_origins: list[str] | None = None
    # Strict is the safe default. None is permitted only when explicitly configured by the operator.
    cookie_samesite: CookieSameSite = "strict"
    max_body_mb: Annotated[float, bounded("security.max_body_mb", 0, 100, unit=" MB", lo_exclusive=True)] = 1.0
    voice_upload_max_mb: Annotated[float, bounded("security.voice_upload_max_mb", 1, 4000, unit=" MB")] = 200.0

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _origins(cls, v: object) -> object:
        if v is None:
            return None
        if not isinstance(v, list):
            raise PydanticCustomError("config_origin", _ORIGIN_MESSAGE)
        normalized = [origin.strip().rstrip("/") if isinstance(origin, str) else origin for origin in v]
        if not all(_is_origin(origin) for origin in normalized):
            raise PydanticCustomError("config_origin", _ORIGIN_MESSAGE)
        if len(set(normalized)) != len(normalized):
            raise ValueError("security.cors_origins entries must be unique")
        return normalized

    @field_validator("cookie_samesite", mode="before")
    @classmethod
    def _samesite(cls, v: object) -> object:
        if isinstance(v, str):
            normalized = v.strip().lower()
            if normalized in {"strict", "none"}:
                return normalized
        raise PydanticCustomError("config_cookie_samesite", _COOKIE_SAMESITE_MESSAGE)


# ===================================================== branding and learning
# Sections below follow the design "Configuration additions" block
# (luim-rebrand-and-custom-branding). Relative paths resolve against the repo root.


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in text)


class BrandingSection(StrictModel):
    """Default_Branding file, Allowed_Icon_Set, font manifest and Brand_Asset limits (Req 3, 23, 31)."""

    default_file: str = Field(default="config/branding/default.json", min_length=1)
    # Default image paths in default_file resolve against this (repo root; /app in images).
    asset_root: str = Field(default=".", min_length=1)
    icon_set_file: str = Field(default="config/branding/icon_set.json", min_length=1)
    srgb_table_file: str = Field(default="config/branding/srgb_linear.json", min_length=1)
    font_manifest: str = Field(default="assets/fonts/fonts.json", min_length=1)
    # Allowed_Font_List. Every non-system family needs a self-hosted file in font_manifest (Req 31.9).
    allowed_fonts: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        default_factory=lambda: ["DM Sans", "Manrope", "Inter", "Fraunces", "Georgia", "Arial"],
        min_length=1,
    )
    asset_max_bytes: Annotated[
        int, bounded("branding.asset_max_bytes", 1, 10485760, unit=" bytes", integer=True)
    ] = 2097152
    asset_max_px: Annotated[int, bounded("branding.asset_max_px", 1, 8192, unit=" px", integer=True)] = 4096
    # Unreferenced Brand_Assets younger than this are kept; the GC job runs hourly.
    asset_gc_min_age_minutes: Annotated[
        int, bounded("branding.asset_gc_min_age_minutes", 10, 1440, unit=" min", integer=True)
    ] = 60
    # The Default_Branding logo may be an animated GIF (only that field; uploads stay PNG/JPEG/WebP).
    default_logo_max_bytes: Annotated[
        int, bounded("branding.default_logo_max_bytes", 1, 16777216, unit=" bytes", integer=True)
    ] = 8388608
    default_logo_max_frames: Annotated[
        int, bounded("branding.default_logo_max_frames", 1, 600, integer=True)
    ] = 300
    default_logo_max_pixels: Annotated[
        int, bounded("branding.default_logo_max_pixels", 1, 1000000000, unit=" px", integer=True)
    ] = 200000000

    @field_validator("allowed_fonts")
    @classmethod
    def _fonts(cls, v: list[str]) -> list[str]:
        if any(name != name.strip() or _has_control_chars(name) for name in v):
            raise ValueError(
                "branding.allowed_fonts entries must be family names with no leading or trailing "
                "spaces and no control characters"
            )
        if len({name.casefold() for name in v}) != len(v):
            raise ValueError("branding.allowed_fonts entries must be unique")
        return v

    def resolve(self, value: str, root: Path = REPO_ROOT) -> Path:
        """``value`` (one of this section's paths) as an absolute path; relative: from ``root``."""
        path = Path(value)
        return path if path.is_absolute() else root / path


class LearningSection(StrictModel):
    """Learning records: per-user write limit and course search bounds (design Part E)."""

    # Lesson completion, saved list and goal writes per user per 60 s.
    write_rate_limit_per_minute: Annotated[
        int, bounded("learning.write_rate_limit_per_minute", 1, 600, integer=True)
    ] = 60
    search_max_results: Annotated[int, bounded("learning.search_max_results", 1, 500, integer=True)] = 50
    search_max_query_chars: Annotated[
        int, bounded("learning.search_max_query_chars", 1, 1000, integer=True)
    ] = 200


def _user_agent_contact(setting: str) -> BeforeValidator:
    """Optional contact for a User-Agent comment: an http(s) URL or an email address.

    None or blank: unset. Whitespace, control characters and parentheses are refused so
    the value cannot break out of the ``(+contact)`` comment or inject a header.
    """
    message = f"{setting} must be an http(s) URL like https://learn.example.com or an email address"
    url_check = _http_base_url(setting).func

    def check(value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if not isinstance(value, str):
            raise PydanticCustomError("config_contact", message)
        text = value.strip()
        if len(text) > 254 or any(ch.isspace() or ch in "()" for ch in text) or _has_control_chars(text):
            raise PydanticCustomError("config_contact", message)
        if _EMAIL.match(text):
            return text
        try:
            return url_check(text)
        except PydanticCustomError:
            raise PydanticCustomError("config_contact", message) from None

    return BeforeValidator(check)


class ResearchSection(StrictModel):
    """Research client settings (Req 4.8)."""

    # Optional OPERATOR (Open Question 12). None: app.public_base_url is used; both unset:
    # the User-Agent carries no contact and startup logs a warning.
    user_agent_contact: Annotated[str | None, _user_agent_contact("research.user_agent_contact")] = None


# ------------------------------------------------------------------------ root


class AppConfig(StrictModel):
    profile: Profile
    app: AppSection = Field(default_factory=AppSection)
    database: DatabaseSection
    redis: RedisSection
    storage: StorageSection = Field(default_factory=StorageSection)
    llm: LLMSection
    voice: VoiceSection
    video: VideoSection = Field(default_factory=VideoSection)
    pacing: PacingSection = Field(default_factory=PacingSection)
    visuals: VisualsSection = Field(default_factory=VisualsSection)
    sandbox: SandboxSection = Field(default_factory=SandboxSection)
    budget: BudgetSection
    modes: ModesSection = Field(default_factory=ModesSection)
    orchestrator: OrchestratorSection = Field(default_factory=OrchestratorSection)
    scripts: ScriptsSection = Field(default_factory=ScriptsSection)
    execute: ExecuteSection = Field(default_factory=ExecuteSection)
    qa: QASection = Field(default_factory=QASection)
    image: ImageSection = Field(default_factory=ImageSection)
    rag: RagSection = Field(default_factory=RagSection)
    publish: PublishSection = Field(default_factory=PublishSection)
    api: ApiSection = Field(default_factory=ApiSection)
    auth: AuthSection = Field(default_factory=AuthSection)
    access: AccessSection = Field(default_factory=AccessSection)
    email: EmailSection = Field(default_factory=EmailSection)
    billing: BillingSection = Field(default_factory=BillingSection)
    assistant: AssistantSection = Field(default_factory=AssistantSection)
    retention: RetentionSection = Field(default_factory=RetentionSection)
    legal: LegalSection = Field(default_factory=LegalSection)
    analytics: AnalyticsSection = Field(default_factory=AnalyticsSection)
    alerts: AlertsSection = Field(default_factory=AlertsSection)
    security: SecuritySection = Field(default_factory=SecuritySection)
    branding: BrandingSection = Field(default_factory=BrandingSection)
    learning: LearningSection = Field(default_factory=LearningSection)
    research: ResearchSection = Field(default_factory=ResearchSection)
    secrets: SecretsSection = Field(default_factory=SecretsSection)

    @model_validator(mode="after")
    def _demo_holds_fit_static_interval(self) -> AppConfig:
        """Req 29.11: no configured demo hold may exceed visuals.max_static_interval_s."""
        limit = self.visuals.max_static_interval_s
        sources = (("video.demo", self.video.demo), ("pacing.overrides.demo", self.pacing.overrides.demo))
        problems = []
        for prefix, values in sources:
            for key, field_max in DEMO_HOLD_MAX_S.items():
                hold = getattr(values, key)
                if hold is not None and hold > limit:
                    problems.append(
                        f"{prefix}.{key} must be a number from 0 s to {min(limit, field_max):g} s inclusive "
                        f"(a demo hold may not exceed visuals.max_static_interval_s)"
                    )
        if problems:
            raise PydanticCustomError("demo_hold_exceeds_static_interval", "; ".join(problems))
        return self

    def strict_problems(self) -> list[str]:
        """Production-readiness problems. Empty list means strict checks pass.

        Messages name the setting, never its value.
        """
        problems: list[str] = []
        key = self.secrets.secret_key
        raw = key.get_secret_value() if key is not None else ""
        if not raw:
            problems.append("SECRET_KEY is not set")
        elif raw.lower().startswith(SECRET_KEY_PLACEHOLDER_PREFIX):
            problems.append("SECRET_KEY is still the placeholder value from .env.example")
        elif len(raw) < MIN_SECRET_KEY_LENGTH:
            problems.append(f"SECRET_KEY is shorter than {MIN_SECRET_KEY_LENGTH} characters")
        try:
            password = urlsplit(self.database.url).password
        except ValueError:
            password = None
        if password == DEV_DEFAULT_DB_PASSWORD:
            problems.append("DATABASE_URL still uses the development default password")
        if self.sandbox.allow_dind and not self.sandbox.dind_dedicated_host:
            problems.append(
                "sandbox.allow_dind runs a privileged container; refused unless "
                "sandbox.dind_dedicated_host is true (dedicated, disposable sandbox host)"
            )
        if self.billing.provider == "fake":
            # The fake client confirms payments that never happened.
            problems.append("billing.provider 'fake' is a development stub; production must use stripe")
        problems.extend(self.smtp_readiness_problems())
        problems.extend(self.operator_problems())
        return problems

    def smtp_readiness_problems(self) -> list[str]:
        """Return safe, value-free problems for the auth mail readiness contract."""
        section = self.email
        configured = (section.smtp_host, section.smtp_port, section.from_address)
        any_smtp_setting = any(value is not None for value in configured)
        complete_smtp = all(value is not None for value in configured)
        has_username = self.secrets.smtp_username is not None
        has_password = self.secrets.smtp_password is not None
        has_credentials = has_username or has_password
        problems: list[str] = []

        if not any_smtp_setting:
            if section.no_mail_plan_approved and section.no_mail_plan_documentation:
                return problems
            problems.extend(
                [
                    "email.smtp_host is not set (required for production auth mail)",
                    "email.smtp_port is not set (required for production auth mail)",
                    "email.from_address is not set (required for production auth mail)",
                    "email.no_mail_plan_approved and email.no_mail_plan_documentation are required "
                    "when production auth mail is intentionally disabled",
                ]
            )
            return problems

        if section.no_mail_plan_approved or section.no_mail_plan_documentation:
            problems.append("email.no_mail_plan_* cannot be combined with SMTP settings")
        if not complete_smtp:
            if section.smtp_host is None:
                problems.append("email.smtp_host is not set (required for production auth mail)")
            if section.smtp_port is None:
                problems.append("email.smtp_port is not set (required for production auth mail)")
            if section.from_address is None:
                problems.append("email.from_address is not set (required for production auth mail)")
            return problems

        if has_credentials and not (has_username and has_password):
            problems.append("SMTP_USERNAME and SMTP_PASSWORD must be supplied together")
        if section.smtp_auth_required and not (has_username and has_password):
            problems.append("SMTP_USERNAME and SMTP_PASSWORD are required by email.smtp_auth_required")
        if not section.require_tls:
            problems.append("email.require_tls is false; production mail must use STARTTLS")
        return problems

    def operator_problems(self, root: Path = REPO_ROOT) -> list[str]:
        """OPERATOR-supplied settings that are missing (they have no default).

        Part of :meth:`strict_problems`, so the prod profile refuses to start until
        each is set; ``load_config(..., strict=False)`` still loads. Each message
        names the setting, never a value. ``root`` resolves relative paths.
        """
        missing: list[str] = []

        def need(setting: str, value: object) -> None:
            if value is None or (isinstance(value, (str, list)) and len(value) == 0):
                missing.append(setting)

        need("app.public_base_url", self.app.public_base_url)
        need("billing.usd_per_credit", self.billing.usd_per_credit)
        need("billing.monthly_caps_usd.per_user", self.billing.monthly_caps_usd.per_user)
        need("billing.monthly_caps_usd.platform", self.billing.monthly_caps_usd.platform)
        if self.billing.plans is None:  # [] is an explicit "no Plans" (Req 8.2)
            missing.append("billing.plans")
        need("legal.documents", self.legal.documents)
        need("security.cors_origins", self.security.cors_origins)
        need("assistant.support.email", self.assistant.support.email)
        need("retention.financial_records", self.retention.financial_records)

        problems = [f"{setting} is not set (operator-supplied value, no default)" for setting in missing]
        if self.legal.documents:
            present = {d.type for d in self.legal.documents}
            absent = [t for t in LEGAL_DOCUMENT_TYPES if t not in present]
            if absent:
                problems.append(f"legal.documents has no {', '.join(absent)} document (Req 22.10)")
        if self.assistant.enabled and not has_knowledge_base_content(self.assistant.knowledge_base_path(root)):
            problems.append(
                "assistant.knowledge_base_dir has no Knowledge_Base content "
                "(operator-supplied *.md files other than README.md)"
            )
        return problems
