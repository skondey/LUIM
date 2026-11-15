"""Multi-provider LLM client built on LiteLLM (Req 4.8).

Features:

* **Model router**: ``role`` -> ``config.llm.router[role]``, else the ``llm`` defaults.
  Providers: ``anthropic`` ("anthropic/<model>"), ``openai`` ("openai/<model>"),
  ``azure`` ("azure/<deployment>", needs ``AZURE_API_BASE``).
* **Retries**: exponential backoff with jitter (1s, x2, capped at 30s) on transient
  errors only (rate limit, timeout, connection, 5xx). Auth / bad-request errors fail fast.
* **Structured output**: :meth:`LLMClient.complete_json` asks for JSON matching a
  pydantic model (``response_format`` json_schema + a system instruction),
  validates it, and makes one repair attempt on failure.
* **Adaptive parameters**: params listed in ``llm.unsupported_params`` for a model
  are never sent. If a provider rejects a param at runtime ("`temperature` is
  deprecated for this model", "tool_choice ... not supported"), the client drops
  it, remembers that for the model, and retries immediately.
* **Usage & cost**: every call returns an :class:`LLMResponse` with tokens and cost
  and is added to a :class:`~ddi_ai.llm.usage.UsageTracker` that enforces the
  per-run ceiling (``budget.per_run_ceiling_usd``) *before* each call.

API keys come from ``config.secrets`` and are unwrapped only when building the
call. They are never logged, and provider error text is redacted.

``completion_fn`` defaults to ``litellm.acompletion`` (imported lazily). Tests
inject a fake async function returning LiteLLM-shaped responses.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, TypeVar

from pydantic import BaseModel

from ddi_ai.config.schema import AppConfig, ModelRoute
from ddi_ai.llm.errors import LLMAccountError, LLMConfigError, LLMError, LLMStructuredOutputError
from ddi_ai.llm.usage import UsageRecord, UsageTracker, estimate_cost, pricing_from_config, response_cost

logger = logging.getLogger(__name__)

CompletionFn = Callable[..., Awaitable[Any]]
SleepFn = Callable[[float], Awaitable[Any]]
Messages = Sequence[Mapping[str, Any]]
T = TypeVar("T", bound=BaseModel)

# provider -> (secrets field, env var name shown in errors)
PROVIDER_KEYS: dict[str, tuple[str, str]] = {
    "anthropic": ("anthropic_api_key", "ANTHROPIC_API_KEY"),
    "openai": ("openai_api_key", "OPENAI_API_KEY"),
    "azure": ("azure_api_key", "AZURE_API_KEY"),
}
# Header that scopes an Anthropic request to a workspace (ANTHROPIC_WORKSPACE_ID).
ANTHROPIC_WORKSPACE_HEADER = "anthropic-workspace-id"
# Providers where LiteLLM accepts response_format={"type": "json_schema", ...}.
JSON_SCHEMA_PROVIDERS = frozenset({"openai", "azure", "anthropic"})

_RETRYABLE_STATUS = frozenset({408, 409, 425, 429})
_TRANSIENT_NAMES = frozenset(
    {
        "RateLimitError",
        "Timeout",
        "APITimeoutError",
        "APIConnectionError",
        "ServiceUnavailableError",
        "InternalServerError",
        "BadGatewayError",
    }
)
_PERMANENT_NAMES = frozenset(
    {
        "AuthenticationError",
        "PermissionDeniedError",
        "BadRequestError",
        "NotFoundError",
        "UnprocessableEntityError",
        "ContextWindowExceededError",
        "ContentPolicyViolationError",
        "UnsupportedParamsError",
    }
)


# Params the client may drop for a model (config or learned at runtime).
ADAPTABLE_PARAMS = ("temperature", "top_p", "response_format", "max_tokens")
# Max "drop a rejected param and retry" rounds per call.
MAX_PARAM_ADAPTATIONS = 3
# Upper bound for the larger-budget retry after a truncated JSON reply.
MAX_JSON_OUTPUT_TOKENS = 32000
# finish_reason values meaning "stopped at the output token limit"
# (LiteLLM normalizes Anthropic's stop_reason "max_tokens" to "length").
TRUNCATED_FINISH_REASONS = frozenset({"length", "max_tokens"})
TRUNCATION_RETRY_INSTRUCTION = (
    "Your previous answer was cut off because it was too long. Reply again with the complete "
    "JSON object, keeping it compact: shorter summaries and only the most important items."
)

_REJECT_WORDS = r"(?:deprecated|not supported|unsupported|does not support|is not allowed)"
_UNSUPPORTED_PATTERNS: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = (
    (
        "temperature",
        (re.compile(rf"temperature.*{_REJECT_WORDS}|{_REJECT_WORDS}.*temperature", re.I | re.S),),
    ),
    (
        "top_p",
        (re.compile(rf"top_p.*{_REJECT_WORDS}|{_REJECT_WORDS}.*top_p", re.I | re.S),),
    ),
    (
        "response_format",
        (
            re.compile(r"tool_choice.*not supported|not supported.*tool_choice", re.I | re.S),
            re.compile(
                r"response_format.*(?:not supported|unsupported|invalid)"
                r"|(?:not supported|unsupported|invalid).*response_format",
                re.I | re.S,
            ),
            re.compile(r"json_schema.*not supported|not supported.*json_schema", re.I | re.S),
        ),
    ),
)
_UNSUPPORTED_ERROR_NAMES = frozenset({"BadRequestError", "UnsupportedParamsError"})
_AUTH_ERROR_NAMES = frozenset({"AuthenticationError", "PermissionDeniedError"})


# ------------------------------------------------------------------ helpers


def unsupported_param_from_error(exc: BaseException, secrets: Sequence[str] = ()) -> str | None:
    """Name of the request param a provider rejected as unsupported, else None.

    Recognises e.g. "`temperature` is deprecated for this model" -> ``"temperature"`` and
    "tool_choice: type \\"tool\\" ... not supported" (LiteLLM's forced tool call for
    ``response_format`` on Anthropic) -> ``"response_format"``. Transient and
    auth errors are never classified. Matching runs on the redacted error text
    plus the exception class name.
    """
    names = {cls.__name__ for cls in type(exc).__mro__}
    if names & _AUTH_ERROR_NAMES or is_transient(exc):
        return None
    text = redact(f"{type(exc).__name__}: {exc}", secrets)
    if names & _UNSUPPORTED_ERROR_NAMES:
        text = f"{text} {' '.join(sorted(names & _UNSUPPORTED_ERROR_NAMES))}"
    for param, patterns in _UNSUPPORTED_PATTERNS:
        if any(p.search(text) for p in patterns):
            return param
    return None


_PROVIDER_LABELS = {"anthropic": "Anthropic", "openai": "OpenAI", "azure": "Azure OpenAI"}
_BILLING_URLS = {
    "anthropic": "https://console.anthropic.com/settings/billing",
    "openai": "https://platform.openai.com/settings/organization/billing",
    "azure": "https://portal.azure.com (Cost Management + Billing)",
}
_BILLING_MARKERS = (
    "credit balance is too low",
    "insufficient_quota",
    "exceeded your current quota",
    "billing",
)
_AUTH_MARKERS = ("invalid x-api-key", "invalid_api_key", "invalid api key", "incorrect api key", "authentication_error")
_PERMISSION_MARKERS = ("permission_error", "permissiondenied", "permission denied")


def _provider_of(exc: BaseException, model: str) -> str | None:
    provider = getattr(exc, "llm_provider", None)
    if isinstance(provider, str) and provider.lower() in _PROVIDER_LABELS:
        return provider.lower()
    prefix = model.split("/", 1)[0].lower() if "/" in model else ""
    return prefix if prefix in _PROVIDER_LABELS else None


def account_error_kind(exc: BaseException, secrets: Sequence[str] = ()) -> str | None:
    """``"billing"`` / ``"auth"`` / ``"permission"`` for account-level provider errors, else None.

    Matches LiteLLM/OpenAI exception classes by name (AuthenticationError,
    PermissionDeniedError, BadRequestError / RateLimitError carrying a billing
    message), HTTP status (401/402/403) and, as a fallback, message substrings.
    Billing is checked first: Anthropic reports "credit balance is too low" as a
    400 BadRequestError and OpenAI reports "insufficient_quota" as a 429.
    """
    if isinstance(exc, LLMError):
        return exc.kind if isinstance(exc, LLMAccountError) else None
    names = {cls.__name__ for cls in type(exc).__mro__}
    status = getattr(exc, "status_code", None)
    text = redact(f"{type(exc).__name__}: {exc}", secrets).lower()
    if status == 402 or any(m in text for m in _BILLING_MARKERS):
        return "billing"
    if "AuthenticationError" in names or status == 401:
        return "auth"
    if "PermissionDeniedError" in names or status == 403:
        return "permission"
    if any(m in text for m in _AUTH_MARKERS):
        return "auth"
    if any(m in text for m in _PERMISSION_MARKERS):
        return "permission"
    return None


def account_error_from_exception(
    exc: BaseException, model: str = "", secrets: Sequence[str] = ()
) -> LLMAccountError | None:
    """Wrap an account-level provider error in a clear :class:`LLMAccountError` (else None).

    The message names the provider and the fix; provider text is redacted and
    shortened, so API keys never appear.
    """
    kind = account_error_kind(exc, secrets)
    if kind is None:
        return None
    provider = _provider_of(exc, model)
    label = _PROVIDER_LABELS.get(provider or "", "LLM provider")
    env = PROVIDER_KEYS[provider][1] if provider in PROVIDER_KEYS else "the provider API key"
    if kind == "billing":
        url = _BILLING_URLS.get(provider or "", "the provider's billing page")
        if provider == "anthropic":
            what = "Anthropic API credit balance is too low"
        elif provider == "openai":
            what = "OpenAI API quota is exhausted (insufficient_quota)"
        else:
            what = f"{label} API billing problem (out of credit or quota)"
        message = f"{what}; add credits at {url} then resume the run"
    elif kind == "auth":
        message = f"{label} API key was rejected (authentication failed); check {env} in .env then resume the run"
    else:
        target = f" model {model}" if model else " the model"
        message = (
            f"{label} API denied access (permission denied); check that {env} has access to{target} "
            "then resume the run"
        )
    detail = redact(f"{type(exc).__name__}: {exc}", secrets)
    detail = detail if len(detail) <= 300 else detail[:300] + " ..."
    return LLMAccountError(f"{message} [{detail}]", kind=kind, provider=provider)


def bare_model_name(model: str) -> str:
    """'anthropic/Claude-Sonnet-5-5' -> 'claude-sonnet-5-5' (key for unsupported-param lookups)."""
    return model.strip().rsplit("/", 1)[-1].lower()



def is_transient(exc: BaseException) -> bool:
    """True for errors worth retrying: rate limits, timeouts, connection problems, 5xx.

    Uses the LiteLLM/OpenAI exception class hierarchy by name (so LiteLLM need
    not be imported) and falls back to a ``status_code`` attribute.
    """
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError)):
        return True
    names = {cls.__name__ for cls in type(exc).__mro__}
    if names & _PERMANENT_NAMES:
        return False
    if names & _TRANSIENT_NAMES:
        return True
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status in _RETRYABLE_STATUS or 500 <= status < 600
    return False


def redact(text: str, secrets: Sequence[str]) -> str:
    for secret in secrets:
        if secret and len(secret) >= 4:
            text = text.replace(secret, "***")
    return text


def _get(obj: Any, key: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        return obj.get(key)
    return getattr(obj, key, None)


def model_string(provider: str, model: str) -> str:
    """LiteLLM model id, e.g. ('anthropic', 'claude-sonnet-5-5') -> 'anthropic/claude-sonnet-5-5'."""
    prefix = f"{provider}/"
    return model if model.startswith(prefix) else prefix + model


def _content_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # content parts
        return "".join(str(_get(part, "text") or "") for part in content)
    return str(content)


def _rough_token_count(messages: Messages) -> int:
    chars = sum(len(_content_text(m.get("content"))) for m in messages)
    return max(1, chars // 4)


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_json(text: str) -> str:
    """Pull the JSON object out of a reply (tolerates ```json fences and stray prose)."""
    stripped = text.strip()
    # A bare JSON object is returned as is: its string values may contain code
    # fences (e.g. narration with ```python ... ```) that must not be mistaken
    # for a fenced JSON reply.
    if stripped.startswith("{") and stripped.endswith("}"):
        return stripped
    fence = _FENCE.search(stripped)
    if fence and fence.group(1).strip().startswith("{"):
        stripped = fence.group(1).strip()
    if stripped.startswith("{"):
        return stripped
    start, end = stripped.find("{"), stripped.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object found in the reply")
    return stripped[start : end + 1]


def _short_error(exc: Exception, limit: int = 1500) -> str:
    text = str(exc)
    return text if len(text) <= limit else text[:limit] + " ..."


# -------------------------------------------------------------------- types


@dataclass(frozen=True)
class RetryPolicy:
    """Exponential backoff: ``min(max_delay, base_delay * factor**n)``, with optional jitter.

    Jitter ("equal jitter") picks a delay uniformly in ``[d/2, d]``.
    """

    base_delay: float = 1.0
    factor: float = 2.0
    max_delay: float = 30.0
    jitter: bool = True

    def delay(self, retry_index: int, rng: random.Random | None = None) -> float:
        d = min(self.max_delay, self.base_delay * (self.factor**retry_index))
        if self.jitter:
            d = d / 2 + (rng or random).uniform(0, d / 2)
        return d


@dataclass(frozen=True)
class ResolvedRoute:
    role: str | None
    provider: str
    model: str
    temperature: float | None  # None -> not sent
    max_tokens: int

    @property
    def litellm_model(self) -> str:
        return model_string(self.provider, self.model)

    @property
    def model_key(self) -> str:
        return bare_model_name(self.model)


@dataclass
class LLMResponse:
    text: str
    model: str
    provider: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Decimal
    latency_s: float
    raw: Any = field(default=None, repr=False, compare=False)
    # False -> no exact price for the model; cost_usd is a conservative family estimate (never 0).
    cost_known: bool = True
    role: str | None = None
    # choices[0].finish_reason as reported by the provider ("stop", "length", ...).
    finish_reason: str | None = None
    # max_tokens sent with the request that produced this response.
    max_tokens: int | None = None

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def truncated(self) -> bool:
        """True if the reply stopped because it hit the output token limit."""
        return (self.finish_reason or "").strip().lower() in TRUNCATED_FINISH_REASONS


@dataclass
class EmbeddingResponse:
    """Result of :meth:`LLMClient.embed`: one vector per input text, in input order."""

    vectors: list[list[float]]
    model: str
    provider: str
    prompt_tokens: int
    cost_usd: Decimal
    latency_s: float
    cost_known: bool = True


# ------------------------------------------------------------------- client


class LLMClient:
    """Async LLM client. One instance can be shared by all agents of a run."""

    def __init__(
        self,
        config: AppConfig,
        completion_fn: CompletionFn | None = None,
        *,
        tracker: UsageTracker | None = None,
        sleep: SleepFn = asyncio.sleep,
        retry_policy: RetryPolicy | None = None,
        rng: random.Random | None = None,
        use_litellm_helpers: bool | None = None,
        embedding_fn: CompletionFn | None = None,
    ) -> None:
        """
        Args:
            config: loaded application config.
            completion_fn: async ``(**kwargs) -> response``; defaults to ``litellm.acompletion``.
            tracker: shared per-run usage tracker; defaults to one built from ``config.budget``.
            sleep: async sleep used between retries (tests pass a recorder).
            retry_policy: backoff settings.
            rng: random source for jitter.
            use_litellm_helpers: use ``litellm`` for token counting and pricing.
                Defaults to True only when the real LiteLLM backend is used, so tests
                with a fake ``completion_fn`` never import LiteLLM.
        """
        self._config = config
        self._completion_fn = completion_fn
        # async (**kwargs) -> embedding response; defaults to litellm.aembedding (see embed()).
        self._embedding_fn = embedding_fn
        self._use_helpers = (completion_fn is None) if use_litellm_helpers is None else use_litellm_helpers
        self._litellm: Any | None = None
        self._sleep = sleep
        self._retry = retry_policy or RetryPolicy()
        self._rng = rng
        self.usage = tracker if tracker is not None else UsageTracker.from_config(config)
        # bare lowercase model name -> params never sent (seeded from config, extended at runtime).
        self._unsupported: dict[str, set[str]] = {}
        for name, params in config.llm.unsupported_params.items():
            self._unsupported.setdefault(bare_model_name(name), set()).update(params)
        # llm.pricing overrides (your actual rates); checked before LiteLLM / built-in estimates.
        self._pricing = pricing_from_config(config)

    def __repr__(self) -> str:
        llm = self._config.llm
        return (
            f"LLMClient(default={llm.default_provider}/{llm.default_model}, "
            f"roles={sorted(llm.router)}, spent_usd={self.usage.cost_usd})"
        )

    # ------------------------------------------------------------ litellm

    def _litellm_module(self) -> Any:
        if self._litellm is None:
            # Use the bundled price map instead of fetching it from the network at import.
            os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
            import litellm

            litellm.suppress_debug_info = True
            self._litellm = litellm
        return self._litellm

    def _helpers(self) -> Any | None:
        if not self._use_helpers:
            return None
        try:
            return self._litellm_module()
        except ImportError:  # pragma: no cover - litellm is a core dependency
            return None

    def _completion(self) -> CompletionFn:
        if self._completion_fn is None:
            self._completion_fn = self._litellm_module().acompletion
        return self._completion_fn

    # ------------------------------------------------------------ routing

    def resolve_route(self, role: str | None = None, route: ModelRoute | None = None) -> ResolvedRoute:
        """Pick provider/model/params: explicit ``route`` > ``router[role]`` > defaults."""
        llm = self._config.llm
        if route is None and role is not None:
            route = llm.router.get(role)
            if route is None:
                logger.debug("no router entry for role %r; using llm defaults", role)
        if route is None:
            return ResolvedRoute(role, llm.default_provider, llm.default_model, llm.temperature, llm.max_tokens)
        return ResolvedRoute(
            role,
            route.provider,
            route.model,
            llm.temperature if route.temperature is None else route.temperature,
            route.max_tokens or llm.max_tokens,
        )

    def _credentials(self, provider: str) -> dict[str, Any]:
        """Call kwargs with the provider's key. Raises LLMConfigError before any network call.

        For Anthropic, a configured ``ANTHROPIC_WORKSPACE_ID`` is sent as the
        ``anthropic-workspace-id`` extra header. No other provider gets it.
        """
        if provider not in PROVIDER_KEYS:
            raise LLMConfigError(f"unsupported LLM provider {provider!r}; expected one of {sorted(PROVIDER_KEYS)}")
        field_name, env_name = PROVIDER_KEYS[provider]
        secret = getattr(self._config.secrets, field_name)
        value = secret.get_secret_value().strip() if secret is not None else ""
        if not value:
            raise LLMConfigError(f"{env_name} is not set; it is required for LLM provider {provider!r} (add it to .env)")
        creds: dict[str, Any] = {"api_key": value}
        if provider == "anthropic":
            workspace = self._config.secrets.anthropic_workspace_id
            workspace_id = workspace.get_secret_value().strip() if workspace is not None else ""
            if workspace_id:
                creds["extra_headers"] = {ANTHROPIC_WORKSPACE_HEADER: workspace_id}
        if provider == "azure":
            azure = self._config.llm.azure
            if not azure.api_base:
                raise LLMConfigError("AZURE_API_BASE is not set; it is required for LLM provider 'azure'")
            creds["api_base"] = azure.api_base
            if azure.api_version:
                creds["api_version"] = azure.api_version
        return creds

    def _secret_values(self) -> list[str]:
        values = []
        for field_name, _ in PROVIDER_KEYS.values():
            secret = getattr(self._config.secrets, field_name)
            if secret is not None:
                values.append(secret.get_secret_value())
        return values

    # -------------------------------------------------------------- calls

    def _count_prompt_tokens(self, model: str, messages: Messages, helpers: Any | None) -> int:
        if helpers is not None:
            try:
                return int(helpers.token_counter(model=model, messages=list(messages)))
            except Exception:  # noqa: BLE001 - fall back to a rough estimate
                pass
        return _rough_token_count(messages)

    async def _call_with_retries(
        self, kwargs: dict[str, Any], model: str, fn: CompletionFn | None = None
    ) -> tuple[Any, float]:
        fn = fn or self._completion()
        attempts = self._config.llm.max_retries + 1
        timeout = self._config.llm.timeout_seconds
        for attempt in range(1, attempts + 1):
            start = time.perf_counter()
            try:
                raw = await asyncio.wait_for(fn(**kwargs), timeout=timeout)
                return raw, time.perf_counter() - start
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - classified below
                # No credit / bad key / no permission: never retried, fatal for the run.
                account = account_error_from_exception(exc, model, self._secret_values())
                if account is not None:
                    logger.error("LLM call to %s failed: %s", model, account)
                    raise account from exc
                transient = is_transient(exc)
                if not transient or attempt == attempts:
                    reason = "non-retryable error" if not transient else f"giving up after {attempt} attempt(s)"
                    detail = redact(f"{type(exc).__name__}: {exc}", self._secret_values())
                    raise LLMError(f"LLM call to {model} failed ({reason}): {detail}") from exc
                delay = self._retry.delay(attempt - 1, self._rng)
                logger.warning(
                    "transient %s from %s (attempt %d/%d); retrying in %.2fs",
                    type(exc).__name__, model, attempt, attempts, delay,
                )
                await self._sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    # ------------------------------------------------- adaptive parameters

    def is_param_supported(self, resolved: ResolvedRoute, param: str) -> bool:
        """False if ``param`` is configured or learned as unsupported for this model.

        ``max_tokens`` is always supported for Anthropic (the API requires it).
        """
        if param == "max_tokens" and resolved.provider == "anthropic":
            return True
        return param not in self._unsupported.get(resolved.model_key, set())

    def _drop_unsupported(self, resolved: ResolvedRoute, kwargs: dict[str, Any]) -> None:
        for param in ADAPTABLE_PARAMS:
            if param in kwargs and not self.is_param_supported(resolved, param):
                kwargs.pop(param)

    def _learn_unsupported(self, err: LLMError, resolved: ResolvedRoute, kwargs: dict[str, Any]) -> str | None:
        """If ``err`` says a param we sent is unsupported: remember it, drop it, return its name."""
        cause = err.__cause__
        if not isinstance(cause, Exception):
            return None
        param = unsupported_param_from_error(cause, self._secret_values())
        if param is None or param not in kwargs:
            return None
        if param == "max_tokens" and resolved.provider == "anthropic":  # pragma: no cover - never classified
            return None
        learned = self._unsupported.setdefault(resolved.model_key, set())
        if param not in learned:
            learned.add(param)
            logger.warning("model %s rejected %s; retrying without it", resolved.litellm_model, param)
        kwargs.pop(param)
        return param

    async def complete(
        self,
        messages: Messages,
        role: str | None = None,
        *,
        route: ModelRoute | None = None,
        **overrides: Any,
    ) -> LLMResponse:
        """Run one chat completion.

        ``overrides`` (``temperature``, ``max_tokens``, ``response_format``, ...) are
        passed to LiteLLM. They cannot change the model, messages, or credentials;
        use ``route=`` to pick a specific model. ``temperature=None`` sends no
        temperature. Params unsupported by the model (configured or learned) are
        dropped.

        Raises:
            LLMConfigError: provider key/settings missing (before any call).
            BudgetExceededError: the worst-case cost would pass the run ceiling.
            LLMError: the call failed after retries, or on a non-retryable error.
        """
        resolved = self.resolve_route(role, route)
        creds = self._credentials(resolved.provider)
        model = resolved.litellm_model
        msgs = [dict(m) for m in messages]
        temperature = overrides.pop("temperature", resolved.temperature)
        max_tokens = int(overrides.pop("max_tokens", resolved.max_tokens))

        # Budget gate: prompt estimate + worst-case completion (max_tokens).
        helpers = self._helpers()
        est_prompt = self._count_prompt_tokens(model, msgs, helpers)
        est_cost, _ = estimate_cost(model, est_prompt, max_tokens, litellm_module=helpers, pricing=self._pricing)
        self.usage.check(est_cost)

        kwargs: dict[str, Any] = {"timeout": self._config.llm.timeout_seconds, "drop_params": True}
        kwargs.update(overrides)
        kwargs.update(model=model, messages=msgs, max_tokens=max_tokens, **creds)
        if temperature is not None:
            kwargs["temperature"] = temperature
        self._drop_unsupported(resolved, kwargs)

        logger.debug("LLM call role=%s model=%s est_prompt_tokens=%d", role, model, est_prompt)
        adaptations = 0
        while True:
            try:
                raw, latency = await self._call_with_retries(kwargs, model)
                break
            except LLMAccountError:
                raise
            except LLMError as err:
                # A rejected param is dropped and the call retried at once (no backoff,
                # not counted against max_retries). Each param is dropped at most once
                # per call because it is removed from kwargs.
                if adaptations >= MAX_PARAM_ADAPTATIONS or self._learn_unsupported(err, resolved, kwargs) is None:
                    raise
                adaptations += 1

        choices = _get(raw, "choices") or []
        if not choices:
            raise LLMError(f"LLM response from {model} contained no choices")
        text = _content_text(_get(_get(choices[0], "message"), "content"))
        finish_reason = _get(choices[0], "finish_reason")
        finish_reason = str(finish_reason) if finish_reason is not None else None
        usage = _get(raw, "usage")
        prompt_tokens = _get(usage, "prompt_tokens")
        completion_tokens = _get(usage, "completion_tokens")
        prompt_tokens = int(prompt_tokens) if prompt_tokens is not None else est_prompt
        completion_tokens = int(completion_tokens) if completion_tokens is not None else max(0, len(text) // 4)

        cost, known = response_cost(
            raw if helpers is not None else None, model, prompt_tokens, completion_tokens,
            litellm_module=helpers, pricing=self._pricing,
        )
        response = LLMResponse(
            text=text,
            model=model,
            provider=resolved.provider,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=cost,
            latency_s=latency,
            raw=raw,
            cost_known=known,
            role=role,
            finish_reason=finish_reason,
            max_tokens=max_tokens,
        )
        self.usage.record(
            UsageRecord(role, model, resolved.provider, prompt_tokens, completion_tokens, cost, known)
        )
        logger.info(
            "LLM call role=%s model=%s tokens=%d+%d cost=$%.5f latency=%.2fs",
            role, model, prompt_tokens, completion_tokens, cost, latency,
        )
        return response

    async def complete_json(
        self,
        messages: Messages,
        schema: type[T],
        role: str | None = None,
        *,
        route: ModelRoute | None = None,
        **overrides: Any,
    ) -> tuple[T, LLMResponse]:
        """Completion parsed into ``schema``. One repair attempt on invalid output.

        If the invalid reply was cut off at the output limit (``finish_reason``
        "length"/"max_tokens"), the repair conversation is skipped: the original
        messages are sent once more with ``max_tokens`` doubled (capped at
        :data:`MAX_JSON_OUTPUT_TOKENS`) and a "be more compact" instruction.

        Returns ``(instance, response)``; ``response`` is the call that produced
        the valid JSON (both calls are counted in :attr:`usage`).

        Raises:
            LLMStructuredOutputError: output still invalid after the repair attempt.
        """
        resolved = self.resolve_route(role, route)
        json_schema = schema.model_json_schema()
        instruction = (
            "Respond ONLY with a single JSON object that conforms to the JSON Schema below. "
            "Do not add prose or markdown code fences.\n"
            f"JSON Schema:\n{json.dumps(json_schema, separators=(',', ':'))}"
        )
        msgs = _with_system_instruction(messages, instruction)
        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": re.sub(r"[^A-Za-z0-9_-]", "_", schema.__name__)[:64],
                "schema": json_schema,
                "strict": False,
            },
        }

        def call_overrides() -> dict[str, Any]:
            # Re-checked per call: the first call may have learned that the model
            # rejects response_format; then the prompt instruction + extract_json carry it.
            kw = dict(overrides)
            if (
                resolved.provider in JSON_SCHEMA_PROVIDERS
                and "response_format" not in kw
                and self.is_param_supported(resolved, "response_format")
            ):
                kw["response_format"] = response_format
            return kw

        response = await self.complete(msgs, role, route=route, **call_overrides())
        try:
            return schema.model_validate_json(extract_json(response.text)), response
        except ValueError as exc:  # pydantic ValidationError and JSONDecodeError are ValueErrors
            first_error = exc

        if response.truncated:
            # A repair conversation would resend the cut-off reply with the same limit
            # and get cut off again. Retry the original request once with more room.
            current = int(overrides.get("max_tokens", resolved.max_tokens))
            if current >= MAX_JSON_OUTPUT_TOKENS:
                raise self._truncation_error(response, schema, role, current, first_error)
            bigger = min(current * 2, MAX_JSON_OUTPUT_TOKENS)
            logger.warning(
                "reply from %s was truncated at max_tokens=%d; retrying with max_tokens=%d",
                response.model, current, bigger,
            )
            retry = [*msgs, {"role": "user", "content": TRUNCATION_RETRY_INSTRUCTION}]
            kw = call_overrides()
            kw["max_tokens"] = bigger
            response = await self.complete(retry, role, route=route, **kw)
            try:
                return schema.model_validate_json(extract_json(response.text)), response
            except ValueError as exc:
                limit = bigger if response.truncated else current
                raise self._truncation_error(response, schema, role, limit, exc) from exc

        logger.warning("structured output from %s failed validation; attempting one repair", response.model)

        repair = [
            *msgs,
            {"role": "assistant", "content": response.text or "(empty reply)"},
            {
                "role": "user",
                "content": (
                    "Your previous reply did not match the required JSON Schema.\n"
                    f"Validation error:\n{_short_error(first_error)}\n"
                    "Reply again with ONLY the corrected JSON object."
                ),
            },
        ]
        response = await self.complete(repair, role, route=route, **call_overrides())
        try:
            return schema.model_validate_json(extract_json(response.text)), response
        except ValueError as exc:
            raise LLMStructuredOutputError(
                f"{response.model} did not return valid {schema.__name__} JSON after a repair attempt: "
                f"{_short_error(exc, 500)}",
                raw_text=response.text,
            ) from exc

    # --------------------------------------------------------- embeddings

    async def embed(
        self,
        texts: Sequence[str],
        role: str | None = "embeddings",
        *,
        model: str | None = None,
        provider: str | None = None,
        **overrides: Any,
    ) -> EmbeddingResponse:
        """Embed ``texts`` in one call (task 23.1).

        ``model`` / ``provider`` name the embedding model (e.g. ``openai`` /
        ``text-embedding-3-small``); without them ``llm.router[role]`` is used.
        Chat defaults are never used: a chat model cannot embed. Cost is
        budget-checked before the call and recorded in :attr:`usage`
        (input tokens only). Retries follow :meth:`complete`.
        """
        texts = [str(t) for t in texts]
        if not texts:
            return EmbeddingResponse([], model or "", provider or "", 0, Decimal(0), 0.0)
        if model is None:
            route = self._config.llm.router.get(role) if role is not None else None
            if route is None:
                raise LLMConfigError(
                    f"no embedding model given and no llm.router entry for role {role!r}"
                )
            provider, model = route.provider, route.model
        provider = provider or "openai"
        creds = self._credentials(provider)
        litellm_model = model_string(provider, model)

        helpers = self._helpers()
        est_tokens = max(1, sum(len(t) for t in texts) // 4)
        est_cost, _ = estimate_cost(litellm_model, est_tokens, 0, litellm_module=helpers, pricing=self._pricing)
        self.usage.check(est_cost)

        fn = self._embedding_fn
        if fn is None:
            fn = self._embedding_fn = self._litellm_module().aembedding
        kwargs: dict[str, Any] = {"timeout": self._config.llm.timeout_seconds}
        kwargs.update(overrides)
        kwargs.update(model=litellm_model, input=texts, **creds)
        raw, latency = await self._call_with_retries(kwargs, litellm_model, fn)

        data = sorted(_get(raw, "data") or [], key=lambda d: _get(d, "index") or 0)
        vectors = [[float(x) for x in (_get(d, "embedding") or [])] for d in data]
        if len(vectors) != len(texts) or any(not v for v in vectors):
            raise LLMError(f"embedding response from {litellm_model} had {len(vectors)} vectors for {len(texts)} texts")
        tokens = _get(_get(raw, "usage"), "prompt_tokens")
        tokens = int(tokens) if tokens is not None else est_tokens
        cost, known = estimate_cost(litellm_model, tokens, 0, litellm_module=helpers, pricing=self._pricing)
        self.usage.record(UsageRecord(role, litellm_model, provider, tokens, 0, cost, known))
        logger.info(
            "embedding call role=%s model=%s texts=%d tokens=%d cost=$%.6f latency=%.2fs",
            role, litellm_model, len(texts), tokens, cost, latency,
        )
        return EmbeddingResponse(vectors, litellm_model, provider, tokens, cost, latency, known)

    @staticmethod
    def _truncation_error(
        response: LLMResponse, schema: type[BaseModel], role: str | None, max_tokens: int, exc: Exception
    ) -> LLMStructuredOutputError:
        where = f"llm.router.{role}.max_tokens" if role else "llm.max_tokens"
        state = "was truncated" if response.truncated else "was invalid after an earlier reply was truncated"
        return LLMStructuredOutputError(
            f"{response.model} did not return valid {schema.__name__} JSON: the reply {state} "
            f"(truncated at max_tokens={max_tokens}). Raise {where} in config/base.yaml "
            f"or ask for less output. Last error: {_short_error(exc, 300)}",
            raw_text=response.text,
            truncated=True,
        )


def _with_system_instruction(messages: Messages, instruction: str) -> list[dict[str, Any]]:
    msgs = [dict(m) for m in messages]
    if msgs and msgs[0].get("role") == "system" and isinstance(msgs[0].get("content"), str):
        msgs[0]["content"] = f"{msgs[0]['content']}\n\n{instruction}"
    else:
        msgs.insert(0, {"role": "system", "content": instruction})
    return msgs
