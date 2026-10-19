"""Errors raised by the LLM client.

Messages never include API keys. Provider error text is redacted before it is
wrapped (see :func:`ddi_ai.llm.client.redact`).
"""

from __future__ import annotations

from decimal import Decimal


class LLMError(Exception):
    """An LLM call failed (after any retries)."""


class LLMConfigError(LLMError):
    """The client is misconfigured for the requested provider (e.g. missing API key)."""


class LLMAccountError(LLMError):
    """The provider rejected the account itself: no credit, bad key, or no permission.

    Fatal for the whole run: every later call would fail the same way, so agents
    must re-raise it instead of degrading to fallbacks. The run fails with this
    message and can be resumed (``ddi resume RUN_ID``) once the account is fixed.

    ``kind`` is ``"billing"``, ``"auth"`` or ``"permission"``.
    """

    KINDS = ("billing", "auth", "permission")

    def __init__(self, message: str, *, kind: str, provider: str | None = None) -> None:
        super().__init__(message)
        if kind not in self.KINDS:
            raise ValueError(f"unknown LLMAccountError kind {kind!r}")
        self.kind = kind
        self.provider = provider


def find_account_error(exc: BaseException | None) -> LLMAccountError | None:
    """The :class:`LLMAccountError` in ``exc``'s cause/context chain, if any."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, LLMAccountError):
            return exc
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return None


class LLMStructuredOutputError(LLMError):
    """The model did not return JSON matching the requested schema, even after a repair attempt."""

    def __init__(self, message: str, *, raw_text: str | None = None, truncated: bool = False) -> None:
        super().__init__(message)
        self.raw_text = raw_text
        # True when the failure came from replies cut off at the max_tokens output limit.
        self.truncated = truncated


class BudgetExceededError(LLMError):
    """A call was blocked because it could push the run over its cost ceiling."""

    def __init__(self, message: str, *, spent_usd: Decimal, estimated_usd: Decimal, ceiling_usd: Decimal) -> None:
        super().__init__(message)
        self.spent_usd = spent_usd
        self.estimated_usd = estimated_usd
        self.ceiling_usd = ceiling_usd
