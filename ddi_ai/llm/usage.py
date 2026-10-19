"""Token usage, cost estimation, and the per-run budget ceiling (Req 24.4-24.5, 29.3-29.4).

Costs are resolved in this order:

1. ``litellm`` (``completion_cost`` / ``cost_per_token``) when the real LiteLLM
   backend is used and it knows the model.
2. :data:`FALLBACK_PRICES`: exact or prefix match on the bare model name. These
   are **estimates** (USD per 1M tokens, list prices at the time of writing) and
   may drift. Reported as ``cost_known=True``.
3. :data:`FAMILY_PRICES`: a deliberately **conservative** per-family estimate
   (opus/fable/mythos, sonnet, haiku; anything else is priced like opus). Used
   for newer models neither LiteLLM nor the table knows. Reported as
   ``cost_known=False`` so callers still warn, but the estimated cost is used
   for both the pre-call budget check and the recorded cost. An unknown model
   never costs $0, so the per-run budget ceiling stays effective.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ddi_ai.llm.errors import BudgetExceededError

logger = logging.getLogger(__name__)

_MILLION = Decimal(1_000_000)

# model name (no provider prefix) -> (input USD / 1M tokens, output USD / 1M tokens). ESTIMATES.
FALLBACK_PRICES: dict[str, tuple[Decimal, Decimal]] = {
    "claude-opus-4": (Decimal("15"), Decimal("75")),
    "claude-sonnet-4-5": (Decimal("3"), Decimal("15")),
    "claude-sonnet-4": (Decimal("3"), Decimal("15")),
    "claude-haiku-4-5": (Decimal("1"), Decimal("5")),
    "claude-3-5-haiku": (Decimal("0.8"), Decimal("4")),
    "gpt-4.1": (Decimal("2"), Decimal("8")),
    "gpt-4.1-mini": (Decimal("0.4"), Decimal("1.6")),
    "gpt-4.1-nano": (Decimal("0.1"), Decimal("0.4")),
    "gpt-4o": (Decimal("2.5"), Decimal("10")),
    "gpt-4o-mini": (Decimal("0.15"), Decimal("0.6")),
    # Embedding models (input tokens only; task 23.1).
    "text-embedding-3-small": (Decimal("0.02"), Decimal("0")),
    "text-embedding-3-large": (Decimal("0.13"), Decimal("0")),
}

# Conservative per-family ESTIMATES (USD / 1M tokens) for models with no exact price.
# Matched as substrings of the bare model name, in this order.
FAMILY_PRICES: tuple[tuple[str, tuple[Decimal, Decimal]], ...] = (
    ("opus", (Decimal("15"), Decimal("75"))),
    ("fable", (Decimal("15"), Decimal("75"))),
    ("mythos", (Decimal("15"), Decimal("75"))),
    ("sonnet", (Decimal("3"), Decimal("15"))),
    ("haiku", (Decimal("1"), Decimal("5"))),
)
UNKNOWN_FAMILY = "unknown"
UNKNOWN_FAMILY_PRICE: tuple[Decimal, Decimal] = (Decimal("15"), Decimal("75"))


def _bare_model(model: str) -> str:
    """'anthropic/claude-sonnet-5-5' -> 'claude-sonnet-5-5'."""
    return model.rsplit("/", 1)[-1].lower()


def fallback_price(model: str) -> tuple[Decimal, Decimal] | None:
    """Exact match, else the longest table key the model name starts with (handles dated suffixes)."""
    name = _bare_model(model)
    if name in FALLBACK_PRICES:
        return FALLBACK_PRICES[name]
    matches = [k for k in FALLBACK_PRICES if name.startswith(k)]
    return FALLBACK_PRICES[max(matches, key=len)] if matches else None


def model_family(model: str) -> str:
    """Pricing family of a model name ('opus', 'fable', 'mythos', 'sonnet', 'haiku' or 'unknown')."""
    name = _bare_model(model)
    for family, _ in FAMILY_PRICES:
        if family in name:
            return family
    return UNKNOWN_FAMILY


def family_price(model: str) -> tuple[Decimal, Decimal]:
    """Conservative family ESTIMATE; never ``None`` (unknown families are priced like opus)."""
    family = model_family(model)
    return dict(FAMILY_PRICES).get(family, UNKNOWN_FAMILY_PRICE)


def _price_tokens(price: tuple[Decimal, Decimal], prompt_tokens: int, completion_tokens: int) -> Decimal:
    return (Decimal(prompt_tokens) * price[0] + Decimal(completion_tokens) * price[1]) / _MILLION


def to_decimal(value: float | int | str | Decimal) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


# model name -> (input USD / 1M tokens, output USD / 1M tokens), from ``llm.pricing``.
Pricing = Mapping[str, tuple[Decimal, Decimal]]


def pricing_from_config(config: Any) -> dict[str, tuple[Decimal, Decimal]]:
    """``llm.pricing`` as a lookup table keyed by lowercase model name (as written and bare)."""
    table: dict[str, tuple[Decimal, Decimal]] = {}
    entries = getattr(getattr(config, "llm", None), "pricing", None) or {}
    for name, price in entries.items():
        rates = (to_decimal(price.input_per_mtok), to_decimal(price.output_per_mtok))
        table[name.lower()] = rates
        table.setdefault(_bare_model(name), rates)
    return table


def configured_price(model: str, pricing: Pricing | None) -> tuple[Decimal, Decimal] | None:
    """Price from ``llm.pricing``: exact (provider-prefixed) name first, then the bare name."""
    if not pricing:
        return None
    return pricing.get(model.lower()) or pricing.get(_bare_model(model))


def estimate_cost(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    *,
    litellm_module: Any | None = None,
    pricing: Pricing | None = None,
) -> tuple[Decimal, bool]:
    """Return ``(cost_usd, known)`` for a token count.

    ``pricing`` (from ``llm.pricing``) wins over every other source.
    ``known=False`` means no exact price exists and ``cost_usd`` is the
    conservative family estimate (never 0 for a non-empty call).
    """
    configured = configured_price(model, pricing)
    if configured is not None:
        return _price_tokens(configured, prompt_tokens, completion_tokens), True
    if litellm_module is not None:
        try:
            prompt_cost, completion_cost = litellm_module.cost_per_token(
                model=model, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens
            )
            total = to_decimal(prompt_cost) + to_decimal(completion_cost)
            if total > 0 or (prompt_tokens == 0 and completion_tokens == 0):
                return total, True
        except Exception:  # noqa: BLE001 - unknown model / pricing error -> fall back
            pass
    price = fallback_price(model)
    if price is not None:
        return _price_tokens(price, prompt_tokens, completion_tokens), True
    return _price_tokens(family_price(model), prompt_tokens, completion_tokens), False


def response_cost(
    raw_response: Any,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    *,
    litellm_module: Any | None = None,
    pricing: Pricing | None = None,
) -> tuple[Decimal, bool]:
    """Actual cost of a completed call.

    Order: configured ``pricing``, ``litellm.completion_cost``, then :func:`estimate_cost`.
    """
    if configured_price(model, pricing) is not None:
        return estimate_cost(model, prompt_tokens, completion_tokens, pricing=pricing)
    if litellm_module is not None and raw_response is not None:
        try:
            cost = to_decimal(litellm_module.completion_cost(completion_response=raw_response))
            if cost > 0:
                return cost, True
        except Exception:  # noqa: BLE001
            pass
    return estimate_cost(model, prompt_tokens, completion_tokens, litellm_module=litellm_module)


# Models already warned about as unpriced in this process (warning is logged once per model).
_unpriced_warned: set[str] = set()
_unpriced_lock = threading.Lock()


def warn_unpriced_once(record: UsageRecord) -> bool:
    """Log the "no exact price" warning for ``record.model`` once per process. True if logged."""
    key = record.model.lower()
    with _unpriced_lock:
        if key in _unpriced_warned:
            return False
        _unpriced_warned.add(key)
    logger.warning(
        "no exact price for model %s; using conservative %s estimate ($%.6f recorded). "
        "Set llm.pricing.%s in config to your actual rates. Not repeated for this model.",
        record.model, model_family(record.model), record.cost_usd, _bare_model(record.model),
    )
    return True


def reset_unpriced_warnings() -> None:
    """Forget which models were warned about (tests)."""
    with _unpriced_lock:
        _unpriced_warned.clear()


@dataclass
class UsageRecord:
    role: str | None
    model: str
    provider: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Decimal
    cost_known: bool


@dataclass
class UsageTracker:
    """Accumulates LLM usage for one run and enforces the hard cost ceiling.

    Create one per generation run (``UsageTracker.from_config(cfg)``) and share
    it across clients/agents. Thread-safe for simple accumulation.
    """

    ceiling_usd: Decimal | None = None
    warn_at_fraction: float | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: Decimal = Decimal(0)
    calls: int = 0
    unknown_cost_calls: int = 0
    records: list[UsageRecord] = field(default_factory=list)
    _warned: bool = field(default=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.ceiling_usd is not None:
            self.ceiling_usd = to_decimal(self.ceiling_usd)

    @classmethod
    def from_config(cls, config: Any) -> UsageTracker:
        return cls(
            ceiling_usd=to_decimal(config.budget.per_run_ceiling_usd),
            warn_at_fraction=config.budget.warn_at_fraction,
        )

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def remaining_usd(self) -> Decimal | None:
        return None if self.ceiling_usd is None else self.ceiling_usd - self.cost_usd

    def check(self, estimated_usd: Decimal) -> None:
        """Raise :class:`BudgetExceededError` if spending ``estimated_usd`` more would pass the ceiling."""
        if self.ceiling_usd is None:
            return
        estimated_usd = to_decimal(estimated_usd)
        if self.cost_usd + estimated_usd > self.ceiling_usd:
            raise BudgetExceededError(
                f"LLM call blocked: spent ${self.cost_usd:.4f} + estimated ${estimated_usd:.4f} "
                f"would exceed the per-run ceiling of ${self.ceiling_usd:.2f}",
                spent_usd=self.cost_usd,
                estimated_usd=estimated_usd,
                ceiling_usd=self.ceiling_usd,
            )

    def record(self, record: UsageRecord) -> None:
        with self._lock:
            self.calls += 1
            self.prompt_tokens += record.prompt_tokens
            self.completion_tokens += record.completion_tokens
            self.cost_usd += record.cost_usd
            if not record.cost_known:
                self.unknown_cost_calls += 1
            self.records.append(record)
            crossed = (
                self.ceiling_usd is not None
                and self.warn_at_fraction is not None
                and not self._warned
                and self.cost_usd >= self.ceiling_usd * to_decimal(self.warn_at_fraction)
            )
            if crossed:
                self._warned = True
        if crossed:
            logger.warning(
                "LLM spend $%.4f reached %.0f%% of the $%.2f run ceiling",
                self.cost_usd, (self.warn_at_fraction or 0) * 100, self.ceiling_usd,
            )
        if not record.cost_known:
            warn_unpriced_once(record)
