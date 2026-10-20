"""Pydantic schemas for the merged DDI-Ai configuration.

Every model forbids unknown keys so a typo in YAML (or in a ``DDI__`` env
override) fails loudly instead of being silently ignored.

Secrets live only in :class:`SecretsSection`. The loader refuses a
``secrets`` section in YAML; values come from environment variables / ``.env``
and are ``SecretStr`` so they never appear in ``repr`` or dumps.
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

Profile = Literal["dev", "test", "prod"]
Mode = Literal["auto", "review", "plan-only"]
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
SECRET_KEY_PLACEHOLDER_PREFIX = "change_me"
MIN_SECRET_KEY_LENGTH = 32


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_default=True)


# --------------------------------------------------------------------------- app


class AppSection(StrictModel):
    name: str = "DDI-Ai"
    environment: str = "development"
    log_level: LogLevel = "INFO"
    debug: bool = False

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
    # price table and the built-in estimates (ddi_ai.llm.usage).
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
    base_url: str = "https://api.elevenlabs.io"
    # <codec>_<sample_rate>[_<kbps>], e.g. mp3_44100_128, pcm_24000
    output_format: str = Field(default="mp3_44100_128", pattern=r"^[a-z0-9]+_\d+(?:_\d+)?$")
    timeout_seconds: float = Field(default=60.0, gt=0)
    max_retries: int = Field(default=3, ge=0, le=10)
    # ElevenLabs instant cloning accepts at most 25 files per request; more clips are merged.
    max_clone_samples: int = Field(default=25, ge=1, le=25)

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
    # Registry name used for cloning/synthesis (ddi_ai.voice_engine.providers.registry).
    # None -> default_provider. dev/test profiles set "fake" (offline, no API key).
    engine_provider: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    # True: EXECUTE fails when no narration can be produced (no usable voice profile and
    # no usable stock voice). False: narration is skipped with a warning. Stock narration counts.
    required: bool = False
    # Voice profile id used by new runs that do not name one (CLI --voice-profile / API
    # voice_profile_id). None (or "" / "stock"): the stock voice. The profile must still be
    # active with consent covering narration, else narration is skipped (never the stock voice).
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
        # DDI__VOICE__DEFAULT_PROFILE_ID is parsed as YAML: keep ids as strings; "" / "stock" = none.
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
    """Slide backgrounds (``ddi_ai.video_pipeline.slides``).

    mode: ``auto`` = photos from ``dir/<theme>/`` (else ``dir/any/``) when any
    exist, otherwise a brand-colour gradient; ``image`` = photos (gradient with
    a warning when none exist); ``gradient``; ``solid`` = flat theme colour.
    """

    mode: Literal["auto", "image", "gradient", "solid"] = "auto"
    dir: str = "assets/backgrounds"  # relative to the repo root
    overlay_opacity: float = Field(default=0.55, ge=0.0, le=1.0)  # theme-colour wash over photos
    blur_radius: float = Field(default=6.0, ge=0.0, le=50.0)  # Gaussian blur of photos (px)
    vary_per_slide: bool = True  # False: one background per lesson


class VideoDemo(StrictModel):
    """Presentation of recorded demos (``ddi_ai.video_pipeline.demo_render``).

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
    # Technical lessons: share of the lesson duration that must be screen_capture demo shots
    # (narrate-over-demo). Run param demo_emphasis (demo_heavy 0.6 / balanced 0.35 / off 0) overrides it.
    demo_ratio_target: float = Field(default=0.6, ge=0.0, le=0.95)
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
    # turning it on is a security tradeoff (see ddi_ai/sandbox/manager.py).
    allow_dind: bool = False
    # Explicit acknowledgement that this host is a dedicated, disposable sandbox
    # host. Strict (prod) checks refuse allow_dind unless this is also true.
    dind_dedicated_host: bool = False
    # How long a dind sandbox waits for the inner dockerd to answer `docker info`.
    dind_ready_timeout_seconds: float = Field(default=30.0, gt=0, le=600)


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
    """DELIVER phase (task 26). Secrets: DDI_SIGNING_KEY, DDI_WEBHOOK_SECRET, SLACK_WEBHOOK_URL."""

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

ExecuteStage = Literal["sandboxes", "demos", "videos", "thumbnails", "assessments", "widgets"]
EXECUTE_STAGES: tuple[str, ...] = ("sandboxes", "demos", "videos", "thumbnails", "assessments", "widgets")


class ExecuteSection(StrictModel):
    """Optional EXECUTE stages run after scripts + narration (task 24.4 integration)."""

    stages: list[ExecuteStage] = Field(default_factory=lambda: list(EXECUTE_STAGES))
    fail_on_stage_error: bool = False  # true: a failed stage fails the EXECUTE phase
    # true: ignore every fingerprint cache (sandboxes, assessments, widgets, thumbnails,
    # QA accuracy reviews) and regenerate, paying for the LLM / image calls again.
    force_regenerate: bool = False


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
    secrets: SecretsSection = Field(default_factory=SecretsSection)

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
        return problems
