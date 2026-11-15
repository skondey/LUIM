"""Unit tests for ddi_ai.llm (LiteLLM wrapper). No network: a fake completion_fn is injected.

Tests are plain sync functions driving the async API with asyncio.run, so they
don't depend on pytest-asyncio.
"""

from __future__ import annotations

import asyncio
import logging
import random
from decimal import Decimal
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from ddi_ai.config.loader import load_config
from ddi_ai.config.schema import ModelRoute
from ddi_ai.llm import (
    BudgetExceededError,
    LLMClient,
    LLMConfigError,
    LLMError,
    LLMStructuredOutputError,
    RetryPolicy,
    UsageTracker,
    is_transient,
)
from ddi_ai.llm.client import (
    MAX_JSON_OUTPUT_TOKENS,
    ResolvedRoute,
    extract_json,
    model_string,
    unsupported_param_from_error,
)
from ddi_ai.llm.usage import estimate_cost, fallback_price, model_family, reset_unpriced_warnings

ANTHROPIC_KEY = "sk-ant-test-0123456789abcdef"
OPENAI_KEY = "sk-openai-test-0123456789abcdef"
AZURE_KEY = "azure-test-key-0123456789abcdef"
KEYS_ENV = {"ANTHROPIC_API_KEY": ANTHROPIC_KEY, "OPENAI_API_KEY": OPENAI_KEY}
NO_JITTER = RetryPolicy(jitter=False)


# ------------------------------------------------------------------ fakes


class RateLimitError(Exception):
    """Named like litellm.RateLimitError; detected by class name."""


class AuthenticationError(Exception):
    status_code = 401


class StatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


def _reply(
    content: str,
    *,
    as_object: bool = False,
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
    finish_reason: str | None = "stop",
):
    if as_object:  # attribute-style, like litellm.ModelResponse
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(role="assistant", content=content), finish_reason=finish_reason
                )
            ],
            usage=SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens),
        )
    return {
        "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    }


class FakeLLM:
    """Async stand-in for litellm.acompletion. Items: str reply, response object, or exception."""

    def __init__(self, *items):
        self.items = list(items)
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return _reply(item) if isinstance(item, str) else item


class SleepRecorder:
    def __init__(self):
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def make_config(env=None, **llm_overrides):
    overrides = {"llm": llm_overrides} if llm_overrides else None
    return load_config("test", env=KEYS_ENV if env is None else env, overrides=overrides)


def make_client(fake, *, config=None, sleep=None, **kwargs):
    return LLMClient(
        config or make_config(),
        fake,
        sleep=sleep or SleepRecorder(),
        retry_policy=kwargs.pop("retry_policy", NO_JITTER),
        **kwargs,
    )


USER = [{"role": "user", "content": "hello"}]


# ---------------------------------------------------------------- routing


OPENAI_ROUTE = ModelRoute(provider="openai", model="gpt-4.1-mini")
# A model with no unsupported_params entry, so temperature/response_format are sent.
SONNET_4_ROUTE = ModelRoute(provider="anthropic", model="claude-sonnet-4-6", temperature=0.2)
PROVIDER_KEY = {"anthropic": ANTHROPIC_KEY, "openai": OPENAI_KEY}


def test_routing_per_role_and_defaults():
    # Expected values come from the loaded config so model upgrades don't break tests.
    llm = make_config().llm
    client = make_client(FakeLLM())
    planner_cfg, cheap_cfg = llm.router["planner"], llm.router["cheap"]

    planner = client.resolve_route("planner")
    assert (planner.provider, planner.model, planner.temperature) == (
        planner_cfg.provider, planner_cfg.model, planner_cfg.temperature,
    )
    assert planner.max_tokens == llm.max_tokens  # llm default

    cheap = client.resolve_route("cheap")
    assert (cheap.provider, cheap.model, cheap.max_tokens) == (cheap_cfg.provider, cheap_cfg.model, 2048)
    assert cheap.provider == "anthropic" and "haiku" in cheap.model
    assert cheap.temperature == llm.temperature  # llm default

    unknown = client.resolve_route("no-such-role")
    assert (unknown.provider, unknown.model) == (llm.default_provider, llm.default_model)
    assert client.resolve_route(None) == ResolvedRoute(
        None, llm.default_provider, llm.default_model, llm.temperature, llm.max_tokens
    )


def _sends_temperature(client: LLMClient, role: str) -> bool:
    return client.is_param_supported(client.resolve_route(role), "temperature")


def test_call_uses_routed_model_key_and_params():
    llm = make_config().llm
    cheap_cfg, reviewer_cfg = llm.router["cheap"], llm.router["reviewer"]
    fake = FakeLLM("hi", "hi")
    client = make_client(fake)
    asyncio.run(client.complete(USER, role="cheap"))
    asyncio.run(client.complete(USER, role="reviewer", temperature=0.2, max_tokens=50))

    cheap, reviewer = fake.calls
    assert cheap["model"] == model_string(cheap_cfg.provider, cheap_cfg.model)
    assert cheap["api_key"] == PROVIDER_KEY[cheap_cfg.provider]
    assert cheap["max_tokens"] == 2048
    # temperature only goes to models not listed in llm.unsupported_params
    assert cheap.get("temperature") == (llm.temperature if _sends_temperature(client, "cheap") else None)
    assert cheap["messages"] == USER
    assert cheap["timeout"] == llm.timeout_seconds

    assert reviewer["model"] == model_string(reviewer_cfg.provider, reviewer_cfg.model)
    assert reviewer["api_key"] == PROVIDER_KEY[reviewer_cfg.provider]
    assert reviewer["max_tokens"] == 50
    assert reviewer.get("temperature") == (0.2 if _sends_temperature(client, "reviewer") else None)


def test_explicit_temperature_sent_to_model_that_supports_it():
    fake = FakeLLM("hi", "hi")
    client = make_client(fake)
    asyncio.run(client.complete(USER, route=SONNET_4_ROUTE))
    asyncio.run(client.complete(USER, route=SONNET_4_ROUTE, temperature=0.9, max_tokens=50))
    assert fake.calls[0]["temperature"] == 0.2 and fake.calls[0]["max_tokens"] == make_config().llm.max_tokens
    assert fake.calls[1]["temperature"] == 0.9 and fake.calls[1]["max_tokens"] == 50


def test_explicit_openai_route_uses_openai_key():
    fake = FakeLLM("hi")
    response = asyncio.run(make_client(fake).complete(USER, route=OPENAI_ROUTE))
    call = fake.calls[0]
    assert call["model"] == "openai/gpt-4.1-mini"
    assert call["api_key"] == OPENAI_KEY
    assert response.provider == "openai"


@pytest.mark.parametrize(
    ("provider", "model", "expected"),
    [
        ("anthropic", "claude-sonnet-4-5", "anthropic/claude-sonnet-4-5"),
        ("openai", "gpt-4.1-mini", "openai/gpt-4.1-mini"),
        ("azure", "my-deployment", "azure/my-deployment"),
        ("openai", "openai/gpt-4o", "openai/gpt-4o"),  # no double prefix
    ],
)
def test_model_string_per_provider(provider, model, expected):
    assert model_string(provider, model) == expected


def test_azure_route_passes_base_and_version():
    env = {
        **KEYS_ENV,
        "AZURE_API_KEY": AZURE_KEY,
        "AZURE_API_BASE": "https://example.openai.azure.com",
        "AZURE_API_VERSION": "2024-10-21",
    }
    config = make_config(env, router={"azure_role": {"provider": "azure", "model": "my-deploy"}})
    assert config.secrets.azure_api_key.get_secret_value() == AZURE_KEY
    fake = FakeLLM("hi")
    response = asyncio.run(make_client(fake, config=config).complete(USER, role="azure_role"))

    call = fake.calls[0]
    assert call["model"] == "azure/my-deploy"
    assert call["api_key"] == AZURE_KEY
    assert call["api_base"] == "https://example.openai.azure.com"
    assert call["api_version"] == "2024-10-21"
    assert response.provider == "azure"


# ------------------------------------------------------------ config errors


def test_missing_key_raises_before_any_call():
    fake = FakeLLM("never")
    client = make_client(fake, config=make_config(env={}))
    with pytest.raises(LLMConfigError, match="ANTHROPIC_API_KEY"):
        asyncio.run(client.complete(USER))
    with pytest.raises(LLMConfigError, match="OPENAI_API_KEY"):
        asyncio.run(client.complete(USER, route=OPENAI_ROUTE))
    assert fake.calls == []


def test_azure_requires_api_base():
    config = make_config({**KEYS_ENV, "AZURE_API_KEY": AZURE_KEY})
    fake = FakeLLM("never")
    with pytest.raises(LLMConfigError, match="AZURE_API_BASE"):
        asyncio.run(make_client(fake, config=config).complete(USER, route=ModelRoute(provider="azure", model="d")))
    assert fake.calls == []


# ----------------------------------------------------------------- retries


def test_retry_on_transient_then_success_with_exponential_backoff():
    fake = FakeLLM(RateLimitError("slow down"), StatusError(503), TimeoutError(), "ok")
    sleep = SleepRecorder()
    response = asyncio.run(make_client(fake, sleep=sleep).complete(USER))
    assert response.text == "ok"
    assert len(fake.calls) == 4
    assert sleep.delays == [1.0, 2.0, 4.0]


def test_gives_up_after_max_retries():
    fake = FakeLLM(*[StatusError(500) for _ in range(3)])
    sleep = SleepRecorder()
    client = make_client(fake, config=make_config(max_retries=2), sleep=sleep)
    with pytest.raises(LLMError, match="giving up after 3"):
        asyncio.run(client.complete(USER))
    assert len(fake.calls) == 3
    assert sleep.delays == [1.0, 2.0]


@pytest.mark.parametrize("exc", [StatusError(400), StatusError(404)])  # auth errors: see account tests
def test_no_retry_on_permanent_errors(exc):
    fake = FakeLLM(exc, "unused")
    sleep = SleepRecorder()
    with pytest.raises(LLMError, match="non-retryable") as info:
        asyncio.run(make_client(fake, sleep=sleep).complete(USER))
    assert info.value.__cause__ is exc
    assert len(fake.calls) == 1 and sleep.delays == []


def test_timeout_is_enforced_and_retried():
    class Hanging:
        def __init__(self):
            self.calls = 0

        async def __call__(self, **kwargs):
            self.calls += 1
            await asyncio.sleep(5)

    hanging = Hanging()
    client = make_client(hanging, config=make_config(timeout_seconds=0.01, max_retries=1))
    with pytest.raises(LLMError, match="TimeoutError"):
        asyncio.run(client.complete(USER))
    assert hanging.calls == 2


def test_backoff_cap_and_jitter_bounds():
    assert [NO_JITTER.delay(i) for i in range(7)] == [1, 2, 4, 8, 16, 30, 30]
    jittered = RetryPolicy()
    rng = random.Random(1234)
    for i in range(8):
        full = NO_JITTER.delay(i)
        assert full / 2 <= jittered.delay(i, rng) <= full


def test_transient_classification():
    assert is_transient(RateLimitError())
    assert is_transient(StatusError(429)) and is_transient(StatusError(529))
    assert is_transient(ConnectionError())
    assert not is_transient(AuthenticationError())
    assert not is_transient(StatusError(400))
    assert not is_transient(ValueError("boom"))


# ------------------------------------------------------- structured output


class Outline(BaseModel):
    title: str
    lessons: list[str]


def test_structured_output_parses_and_requests_schema():
    fake = FakeLLM('```json\n{"title": "Docker 101", "lessons": ["Images", "Containers"]}\n```')
    outline, response = asyncio.run(
        make_client(fake).complete_json(
            [{"role": "system", "content": "You plan courses."}, *USER], Outline, route=SONNET_4_ROUTE
        )
    )
    assert outline == Outline(title="Docker 101", lessons=["Images", "Containers"])
    assert response.prompt_tokens == 10

    call = fake.calls[0]
    assert call["response_format"]["type"] == "json_schema"
    assert call["response_format"]["json_schema"]["name"] == "Outline"
    assert call["response_format"]["json_schema"]["schema"] == Outline.model_json_schema()
    system = call["messages"][0]
    assert system["role"] == "system"
    assert system["content"].startswith("You plan courses.") and "JSON Schema" in system["content"]
    assert len(call["messages"]) == 2  # instruction merged into the existing system message


def test_structured_output_repair_then_success():
    fake = FakeLLM('{"title": "Docker"}', '{"title": "Docker", "lessons": ["Intro"]}')
    client = make_client(fake)
    outline, _ = asyncio.run(client.complete_json(USER, Outline, role="planner"))
    assert outline.lessons == ["Intro"]
    assert len(fake.calls) == 2

    repair_msgs = fake.calls[1]["messages"]
    assert repair_msgs[-2] == {"role": "assistant", "content": '{"title": "Docker"}'}
    assert repair_msgs[-1]["role"] == "user" and "lessons" in repair_msgs[-1]["content"]
    assert client.usage.calls == 2  # both calls counted


def test_structured_output_repair_failure_raises():
    fake = FakeLLM("not json at all", '{"title": 1}')
    with pytest.raises(LLMStructuredOutputError) as info:
        asyncio.run(make_client(fake).complete_json(USER, Outline))
    assert info.value.raw_text == '{"title": 1}'
    assert len(fake.calls) == 2


TRUNCATED_JSON = '{"title": "Docker", "lessons": ["Images", "Contai'


def _contents(call) -> str:
    return "\n".join(str(m.get("content")) for m in call["messages"])


def test_truncated_reply_retries_once_with_larger_budget(caplog):
    caplog.set_level(logging.WARNING, logger="ddi_ai.llm")
    default = make_config().llm.max_tokens
    fake = FakeLLM(
        _reply(TRUNCATED_JSON, finish_reason="length"),
        '{"title": "Docker", "lessons": ["Images"]}',
    )
    client = make_client(fake)
    outline, response = asyncio.run(client.complete_json(USER, Outline))

    assert outline == Outline(title="Docker", lessons=["Images"])
    assert len(fake.calls) == 2
    first, second = fake.calls
    assert first["max_tokens"] == default
    assert second["max_tokens"] == min(default * 2, MAX_JSON_OUTPUT_TOKENS)
    assert TRUNCATED_JSON not in _contents(second)  # cut-off reply is not resent
    assert not any(m["role"] == "assistant" for m in second["messages"])
    assert second["messages"][-1]["role"] == "user" and "cut off" in second["messages"][-1]["content"]
    assert second["messages"][:-1] == first["messages"]
    assert not response.truncated and response.max_tokens == second["max_tokens"]
    assert client.usage.calls == 2
    assert f"truncated at max_tokens={default}" in caplog.text


def test_truncated_twice_raises_clear_error():
    default = make_config().llm.max_tokens
    fake = FakeLLM(
        _reply(TRUNCATED_JSON, finish_reason="length"),
        _reply(TRUNCATED_JSON, finish_reason="length"),
        "unused",
    )
    with pytest.raises(LLMStructuredOutputError) as info:
        asyncio.run(make_client(fake).complete_json(USER, Outline, role="planner"))
    message = str(info.value)
    assert f"truncated at max_tokens={min(default * 2, MAX_JSON_OUTPUT_TOKENS)}" in message
    assert "llm.router.planner.max_tokens" in message and "config/base.yaml" in message
    assert info.value.truncated is True
    assert len(fake.calls) == 2


def test_truncated_at_cap_raises_without_retry():
    fake = FakeLLM(_reply(TRUNCATED_JSON, finish_reason="max_tokens"), "unused")
    with pytest.raises(LLMStructuredOutputError, match=f"truncated at max_tokens={MAX_JSON_OUTPUT_TOKENS}"):
        asyncio.run(make_client(fake).complete_json(USER, Outline, max_tokens=MAX_JSON_OUTPUT_TOKENS))
    assert len(fake.calls) == 1


def test_non_truncated_invalid_output_uses_repair_path():
    fake = FakeLLM(_reply('{"title": "Docker"}', finish_reason="stop"), '{"title": "Docker", "lessons": []}')
    outline, _ = asyncio.run(make_client(fake).complete_json(USER, Outline))
    assert outline.lessons == []
    second = fake.calls[1]
    assert second["messages"][-2] == {"role": "assistant", "content": '{"title": "Docker"}'}
    assert "cut off" not in second["messages"][-1]["content"]
    assert second["max_tokens"] == fake.calls[0]["max_tokens"]


@pytest.mark.parametrize(
    ("finish_reason", "expected"),
    [("length", True), ("max_tokens", True), ("stop", False), (None, False)],
)
def test_response_truncated_property(finish_reason, expected):
    fake = FakeLLM(_reply("hi", finish_reason=finish_reason), _reply("hi", as_object=True, finish_reason=finish_reason))
    client = make_client(fake)
    for _ in range(2):  # dict-style and attribute-style responses
        response = asyncio.run(client.complete(USER))
        assert response.finish_reason == finish_reason
        assert response.truncated is expected


def test_extract_json_tolerates_prose():
    assert extract_json('Sure! {"a": 1} hope that helps') == '{"a": 1}'
    with pytest.raises(ValueError):
        extract_json("no braces here")


# ------------------------------------------------------- usage and budget


def test_budget_ceiling_blocks_call_before_sending():
    fake = FakeLLM("never")
    client = make_client(fake, tracker=UsageTracker(ceiling_usd=Decimal("0.001")))
    # Worst case for the default (sonnet-family) model: 4096 completion tokens * $15/1M = ~$0.06 > $0.001
    with pytest.raises(BudgetExceededError) as info:
        asyncio.run(client.complete(USER))
    assert fake.calls == []
    assert info.value.ceiling_usd == Decimal("0.001")


def test_budget_counts_prior_spend():
    tracker = UsageTracker(ceiling_usd=Decimal("1.0"))
    tracker.cost_usd = Decimal("0.999")
    fake = FakeLLM("never")
    with pytest.raises(BudgetExceededError):
        asyncio.run(make_client(fake, tracker=tracker).complete(USER, role="cheap"))
    assert fake.calls == []


def test_default_tracker_uses_config_ceiling():
    client = make_client(FakeLLM())
    assert client.usage.ceiling_usd == Decimal("1.0")  # test profile


def test_usage_accumulates_tokens_and_cost():
    fake = FakeLLM("a", _reply("b", as_object=True, prompt_tokens=20, completion_tokens=10))
    client = make_client(fake)
    first = asyncio.run(client.complete(USER, route=OPENAI_ROUTE))
    second = asyncio.run(client.complete(USER, route=OPENAI_ROUTE))

    # gpt-4.1-mini fallback price: $0.40 in / $1.60 out per 1M tokens
    assert first.cost_usd == Decimal("0.000012")  # 10*0.4 + 5*1.6 = 12 / 1M
    assert second.cost_usd == Decimal("0.000024")
    assert first.cost_known and second.text == "b"
    usage = client.usage
    assert (usage.calls, usage.prompt_tokens, usage.completion_tokens) == (2, 30, 15)
    assert usage.cost_usd == Decimal("0.000036")
    assert usage.remaining_usd == Decimal("1.0") - Decimal("0.000036")


def test_unknown_model_uses_conservative_estimate_and_is_flagged(caplog):
    reset_unpriced_warnings()  # the warning is logged once per model per process
    caplog.set_level(logging.WARNING, logger="ddi_ai.llm")
    fake = FakeLLM("hi")  # 10 prompt + 5 completion tokens
    client = make_client(fake)
    response = asyncio.run(client.complete(USER, route=ModelRoute(provider="openai", model="mystery-model")))
    # unknown family -> priced like opus: 10*15 + 5*75 = 525 / 1M
    assert response.cost_known is False
    assert response.cost_usd == Decimal("0.000525") > 0
    assert client.usage.unknown_cost_calls == 1
    assert client.usage.cost_usd == response.cost_usd
    assert "conservative unknown estimate" in caplog.text


def test_unknown_sonnet_version_uses_sonnet_family_estimate():
    cost, known = estimate_cost("anthropic/claude-sonnet-9-9", 1_000_000, 1_000_000)
    assert known is False
    assert cost == Decimal("18")  # $3 in + $15 out
    assert model_family("claude-sonnet-9-9") == "sonnet"
    assert model_family("claude-haiku-9") == "haiku"
    assert model_family("claude-fable-9") == "fable"


def test_budget_gate_blocks_unknown_model():
    fake = FakeLLM("never")
    client = make_client(fake, tracker=UsageTracker(ceiling_usd=Decimal("0.0001")))
    with pytest.raises(BudgetExceededError):
        asyncio.run(client.complete(USER, route=ModelRoute(provider="openai", model="mystery-model")))
    assert fake.calls == []


def test_fallback_price_handles_dated_model_names():
    assert fallback_price("anthropic/claude-sonnet-4-5-20250929") == fallback_price("claude-sonnet-4-5")
    assert fallback_price("openai/gpt-4.1-mini-2025-04-14") == fallback_price("gpt-4.1-mini")
    assert fallback_price("unknown") is None


# ---------------------------------------------------------- secret safety


def test_api_key_never_in_repr_logs_or_errors(caplog):
    caplog.set_level(logging.DEBUG, logger="ddi_ai.llm")
    fake = FakeLLM(
        RateLimitError(f"rate limited for key {ANTHROPIC_KEY}"),
        "ok",
        AuthenticationError(f"invalid x-api-key {ANTHROPIC_KEY}"),
    )
    client = make_client(fake)
    response = asyncio.run(client.complete(USER))
    with pytest.raises(LLMError) as info:
        asyncio.run(client.complete(USER))

    assert fake.calls[0]["api_key"] == ANTHROPIC_KEY  # it is sent to the provider...
    for text in (caplog.text, repr(client), repr(response), str(info.value), repr(client.usage)):
        assert ANTHROPIC_KEY not in text  # ...but never logged or shown
        assert OPENAI_KEY not in text
    assert "***" in str(info.value)
    assert "retrying" in caplog.text


# --------------------------------------------------- adaptive parameters


class BadRequestError(Exception):
    """Named like litellm.BadRequestError (permanent, status 400)."""

    status_code = 400


# Real provider errors seen with litellm 1.104.2 + anthropic/claude-sonnet-5-5.
TEMPERATURE_MSG = (
    'litellm.BadRequestError: AnthropicException - {"type":"error","error":{"type":"invalid_request_error",'
    '"message":"`temperature` is deprecated for this model."}}'
)
TOOL_CHOICE_MSG = (
    'litellm.BadRequestError: AnthropicException - {"type":"error","error":{"type":"invalid_request_error",'
    '"message":"tool_choice: type \\"tool\\" and \\"any\\" are not supported for this model."}}'
)


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (BadRequestError(TEMPERATURE_MSG), "temperature"),
        (BadRequestError(TOOL_CHOICE_MSG), "response_format"),
        (BadRequestError("Unsupported parameter: 'top_p' is not supported with this model."), "top_p"),
        (AuthenticationError("invalid x-api-key"), None),
        (BadRequestError("messages: field required"), None),
        (StatusError(400), None),
    ],
)
def test_unsupported_param_from_error(exc, expected):
    assert unsupported_param_from_error(exc) == expected


def test_rejected_temperature_is_dropped_retried_and_learned(caplog):
    caplog.set_level(logging.WARNING, logger="ddi_ai.llm")
    fake = FakeLLM(BadRequestError(TEMPERATURE_MSG), "ok", "again")
    sleep = SleepRecorder()
    client = make_client(fake, sleep=sleep)

    response = asyncio.run(client.complete(USER, route=SONNET_4_ROUTE))
    assert response.text == "ok"
    assert len(fake.calls) == 2
    assert fake.calls[0]["temperature"] == 0.2
    assert "temperature" not in fake.calls[1]
    assert fake.calls[1]["max_tokens"] == fake.calls[0]["max_tokens"]
    assert sleep.delays == []  # immediate retry, no backoff
    assert "rejected temperature" in caplog.text

    asyncio.run(client.complete(USER, route=SONNET_4_ROUTE))
    assert len(fake.calls) == 3
    assert "temperature" not in fake.calls[2]  # learned for this model
    assert client.usage.calls == 2


def test_rejected_response_format_falls_back_to_prompt_json():
    fake = FakeLLM(
        BadRequestError(TOOL_CHOICE_MSG),
        'Here you go: {"title": "Docker"}',  # invalid -> repair
        '{"title": "Docker", "lessons": ["Intro"]}',
    )
    client = make_client(fake)
    outline, _ = asyncio.run(client.complete_json(USER, Outline, route=SONNET_4_ROUTE))

    assert outline == Outline(title="Docker", lessons=["Intro"])
    assert len(fake.calls) == 3
    assert fake.calls[0]["response_format"]["type"] == "json_schema"
    assert "response_format" not in fake.calls[1]
    assert "response_format" not in fake.calls[2]  # repair call does not re-add it
    assert "JSON Schema" in fake.calls[1]["messages"][0]["content"]


def test_config_seeded_unsupported_params_are_never_sent():
    config = load_config(
        "test",
        env=KEYS_ENV,
        overrides={"llm": {"unsupported_params": {"claude-test-x": ["temperature", "response_format"]}}},
    )
    fake = FakeLLM('{"title": "Docker", "lessons": []}')
    client = make_client(fake, config=config)
    route = ModelRoute(provider="anthropic", model="claude-test-x", temperature=0.3)
    outline, _ = asyncio.run(client.complete_json(USER, Outline, route=route))

    assert outline.title == "Docker"
    assert len(fake.calls) == 1
    assert "temperature" not in fake.calls[0]
    assert "response_format" not in fake.calls[0]
    assert fake.calls[0]["max_tokens"] == config.llm.max_tokens


def test_default_claude_5_5_models_skip_temperature_and_response_format():
    fake = FakeLLM('{"title": "Docker", "lessons": []}')
    asyncio.run(make_client(fake).complete_json(USER, Outline, role="researcher", temperature=0))
    call = fake.calls[0]
    assert call["model"] == "anthropic/claude-sonnet-5-5"
    assert "temperature" not in call and "response_format" not in call
    assert call["max_tokens"] > 0  # always sent to anthropic


def test_temperature_none_in_config_sends_no_temperature():
    fake = FakeLLM("hi")
    client = make_client(fake, config=make_config(temperature=None))
    asyncio.run(client.complete(USER, route=ModelRoute(provider="anthropic", model="claude-sonnet-4-6")))
    assert "temperature" not in fake.calls[0]


def test_repeated_rejection_does_not_loop():
    fake = FakeLLM(BadRequestError(TEMPERATURE_MSG), BadRequestError(TEMPERATURE_MSG), "unused")
    sleep = SleepRecorder()
    with pytest.raises(LLMError, match="non-retryable"):
        asyncio.run(make_client(fake, sleep=sleep).complete(USER, route=SONNET_4_ROUTE))
    assert len(fake.calls) == 2  # one adaptation, then the error surfaces
    assert sleep.delays == []


# ------------------------------------------------------- llm.pricing overrides


def test_configured_pricing_overrides_estimates_and_is_known(caplog):
    reset_unpriced_warnings()
    caplog.set_level(logging.WARNING, logger="ddi_ai.llm")
    config = make_config(pricing={"mystery-model": {"input_per_mtok": "2", "output_per_mtok": "10"}})
    client = make_client(FakeLLM("hi"), config=config)  # 10 prompt + 5 completion tokens
    response = asyncio.run(client.complete(USER, route=ModelRoute(provider="openai", model="mystery-model")))
    assert response.cost_known is True
    assert response.cost_usd == Decimal("0.00007")  # (10*2 + 5*10) / 1M
    assert client.usage.unknown_cost_calls == 0
    assert "no exact price" not in caplog.text


def test_configured_pricing_lookup_prefixed_and_bare():
    pricing = {"claude-sonnet-5-5": (Decimal("1"), Decimal("2"))}
    assert estimate_cost("anthropic/claude-sonnet-5-5", 1_000_000, 1_000_000, pricing=pricing) == (Decimal("3"), True)
    # without a configured price the conservative sonnet estimate is used and flagged unknown
    assert estimate_cost("anthropic/claude-sonnet-5-5", 1_000_000, 1_000_000) == (Decimal("18"), False)


def test_unpriced_warning_logged_once_per_model(caplog):
    reset_unpriced_warnings()
    caplog.set_level(logging.WARNING, logger="ddi_ai.llm")
    client = make_client(FakeLLM("a", "b", "c"))
    for model in ("mystery-model", "mystery-model", "other-mystery"):
        asyncio.run(client.complete(USER, route=ModelRoute(provider="openai", model=model)))
    warnings = [r.getMessage() for r in caplog.records if "no exact price" in r.getMessage()]
    assert len(warnings) == 2
    assert any("mystery-model" in w and "other" not in w for w in warnings)
    assert any("other-mystery" in w for w in warnings)
    assert client.usage.unknown_cost_calls == 3  # still counted every call


def test_pricing_config_rejects_negative_rates():
    with pytest.raises(Exception):
        make_config(pricing={"m": {"input_per_mtok": -1, "output_per_mtok": 1}})


# ------------------------------------------------- account-level errors


from ddi_ai.llm import LLMAccountError, find_account_error  # noqa: E402
from ddi_ai.llm.client import account_error_from_exception, account_error_kind  # noqa: E402

ANTHROPIC_BILLING_MSG = (
    'litellm.BadRequestError: AnthropicException - {"type":"error","error":{"type":"invalid_request_error",'
    '"message":"Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing '
    'to upgrade or purchase credits."}}'
)


class PermissionDeniedError(Exception):
    """Named like litellm.PermissionDeniedError (HTTP 403)."""


class QuotaRateLimitError(RateLimitError):
    """An OpenAI RateLimitError carrying insufficient_quota (subclass keeps the litellm name in the MRO)."""


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (BadRequestError(ANTHROPIC_BILLING_MSG), "billing"),
        (QuotaRateLimitError("You exceeded your current quota ... 'code': 'insufficient_quota'"), "billing"),
        (StatusError(402), "billing"),
        (AuthenticationError("bad key"), "auth"),
        (BadRequestError('{"type":"authentication_error","message":"invalid x-api-key"}'), "auth"),
        (Exception("Error code: 401 - invalid_api_key"), "auth"),
        (PermissionDeniedError("not allowed"), "permission"),
        (StatusError(403), "permission"),
        (RateLimitError("slow down"), None),
        (BadRequestError("messages: field required"), None),
        (StatusError(500), None),
        (TimeoutError(), None),
    ],
)
def test_account_error_kind(exc, kind):
    assert account_error_kind(exc) == kind


def test_account_error_messages_are_actionable_and_redacted():
    billing = account_error_from_exception(
        BadRequestError(ANTHROPIC_BILLING_MSG + f" key={ANTHROPIC_KEY}"), "anthropic/claude-x", [ANTHROPIC_KEY]
    )
    assert isinstance(billing, LLMAccountError) and billing.kind == "billing" and billing.provider == "anthropic"
    assert str(billing).startswith("Anthropic API credit balance is too low")
    assert "https://console.anthropic.com/settings/billing" in str(billing) and "resume the run" in str(billing)
    assert ANTHROPIC_KEY not in str(billing)

    quota = account_error_from_exception(QuotaRateLimitError("insufficient_quota"), "openai/gpt-4.1-mini")
    assert quota.kind == "billing" and "platform.openai.com" in str(quota)

    auth = account_error_from_exception(AuthenticationError("invalid x-api-key"), "anthropic/claude-x")
    assert auth.kind == "auth" and "ANTHROPIC_API_KEY" in str(auth)

    perm = account_error_from_exception(PermissionDeniedError("nope"), "openai/gpt-4.1-mini")
    assert perm.kind == "permission" and "OPENAI_API_KEY" in str(perm)

    assert account_error_from_exception(RateLimitError("slow down"), "anthropic/claude-x") is None


@pytest.mark.parametrize(
    "exc",
    [BadRequestError(ANTHROPIC_BILLING_MSG), QuotaRateLimitError("insufficient_quota"), AuthenticationError("bad key")],
)
def test_account_errors_fail_fast_without_retry(exc):
    fake = FakeLLM(exc, "unused", "unused")
    sleep = SleepRecorder()
    with pytest.raises(LLMAccountError) as info:
        asyncio.run(make_client(fake, sleep=sleep).complete(USER))
    assert info.value.__cause__ is exc
    assert len(fake.calls) == 1 and sleep.delays == []


def test_find_account_error_walks_the_cause_chain():
    account = LLMAccountError("no credit", kind="billing", provider="anthropic")
    try:
        try:
            raise account
        except LLMAccountError as inner:
            raise RuntimeError("phase failed") from inner
    except RuntimeError as outer:
        assert find_account_error(outer) is account
    assert find_account_error(ValueError("x")) is None


# ------------------------------------------------------- anthropic workspace header

WORKSPACE_ID = "wrkspc_test_0123456789abcdef"
WORKSPACE_HEADER = "anthropic-workspace-id"


def test_anthropic_call_sends_workspace_header_when_set():
    config = make_config({**KEYS_ENV, "ANTHROPIC_WORKSPACE_ID": WORKSPACE_ID})
    fake = FakeLLM("hi")
    asyncio.run(make_client(fake, config=config).complete(USER, route=SONNET_4_ROUTE))

    call = fake.calls[0]
    assert call["model"].startswith("anthropic/")
    assert call["extra_headers"] == {WORKSPACE_HEADER: WORKSPACE_ID}


def test_openai_call_never_sends_workspace_header_even_when_set():
    config = make_config({**KEYS_ENV, "ANTHROPIC_WORKSPACE_ID": WORKSPACE_ID})
    fake = FakeLLM("hi")
    asyncio.run(make_client(fake, config=config).complete(USER, route=OPENAI_ROUTE))

    call = fake.calls[0]
    assert call["model"] == "openai/gpt-4.1-mini"
    assert "extra_headers" not in call
    assert WORKSPACE_ID not in repr(call)


def test_anthropic_call_has_no_workspace_header_when_unset():
    fake = FakeLLM("hi")
    asyncio.run(make_client(fake).complete(USER, route=SONNET_4_ROUTE))

    assert "extra_headers" not in fake.calls[0]
