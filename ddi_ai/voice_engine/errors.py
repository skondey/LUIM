"""Voice engine exceptions.

Messages never contain API keys: provider error text is redacted before it is
put into an exception (see :func:`ddi_ai.llm.client.redact`).
"""

from __future__ import annotations


class VoiceEngineError(Exception):
    """Base class for every voice engine error."""


class ConsentRequiredError(VoiceEngineError):
    """Cloning or synthesis was attempted without valid consent (Req 11.1).

    Raised when the consent record is missing, revoked, expired, not yet
    signed, lacks passed live verification, or does not cover the requested
    course / use.
    """


class ProviderNotFoundError(VoiceEngineError, KeyError):
    """No provider is registered under the requested name."""

    def __str__(self) -> str:  # KeyError would otherwise repr() the message
        return str(self.args[0]) if self.args else "provider not found"


class VoiceProviderConfigError(VoiceEngineError):
    """Provider misconfigured (e.g. missing API key). Raised before any network call."""


class VoiceProviderError(VoiceEngineError):
    """A provider call failed. ``status_code`` is the HTTP status when there was one."""

    def __init__(self, message: str, *, status_code: int | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class VoiceProviderAuthError(VoiceProviderError):
    """The provider rejected the credentials (HTTP 401/403). Never retried."""


class VoiceProviderRequestError(VoiceProviderError):
    """The provider rejected the request itself (HTTP 400/422). Never retried."""


class VoiceNotFoundError(VoiceProviderError):
    """The provider does not know the voice id (HTTP 404)."""


class VoiceProviderRateLimitError(VoiceProviderError):
    """Still rate limited (HTTP 429) after all retries."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message, status_code=429, retryable=True)
        self.retry_after = retry_after


class MissingDependencyError(VoiceEngineError, ImportError):
    """An optional audio dependency is not installed (see requirements-voice.txt)."""

    def __init__(self, package: str, purpose: str) -> None:
        super().__init__(
            f"the optional package {package!r} is required for {purpose}; "
            f"install it with: pip install -r requirements-voice.txt"
        )
        self.package = package
