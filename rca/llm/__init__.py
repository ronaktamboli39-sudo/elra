"""LLM adapters: build_llm(config) -> LLMClient (see rca.contracts.LLMClient).

Importing this package never requires the google-genai or anthropic SDKs to
be installed; those are imported lazily, only when build_llm() actually
picks that provider (see factory.py). This keeps `provider: mock` fully
usable with just this repo's own requirements installed.
"""
from __future__ import annotations

from .errors import LLMConfigError, LLMError, LLMRateLimitedError, LLMValidationError
from .factory import build_llm
from .mock import MockLLMClient

__all__ = [
    "build_llm",
    "MockLLMClient",
    "LLMError",
    "LLMConfigError",
    "LLMValidationError",
    "LLMRateLimitedError",
]
