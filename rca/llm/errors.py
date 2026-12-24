"""Error types raised by rca.llm adapters."""
from __future__ import annotations


class LLMError(Exception):
    """Base class for all LLM-adapter failures."""


class LLMValidationError(LLMError):
    """The provider never returned JSON that validated against the requested schema,
    even after retries."""


class LLMRateLimitedError(LLMError):
    """The provider kept rate-limiting us past the retry budget."""


class LLMConfigError(LLMError):
    """The adapter was misconfigured (missing API key, unknown provider, ...)."""
