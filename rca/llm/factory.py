"""Public entry point: rca.llm.build_llm(config) -> LLMClient."""
from __future__ import annotations

import os

from .errors import LLMConfigError
from .mock import MockLLMClient


def build_llm(config: dict):
    """Build an LLMClient from a config.yaml-shaped dict.

    config["llm"] = {"provider": "gemini"|"anthropic"|"mock", "model": "..."}
    Model falls back to the LLM_MODEL env var, then a per-provider default.
    API keys come from GEMINI_API_KEY / ANTHROPIC_API_KEY (or
    config["llm"]["api_key"], mainly useful for tests).
    """
    llm_cfg = (config or {}).get("llm") or {}
    provider = (os.environ.get("LLM_PROVIDER") or llm_cfg.get("provider") or "mock").lower()
    model = llm_cfg.get("model") or os.environ.get("LLM_MODEL") or None

    if provider == "mock":
        return MockLLMClient(responses=llm_cfg.get("script"))

    if provider == "gemini":
        from .gemini_client import GeminiLLMClient

        api_key = llm_cfg.get("api_key") or os.environ.get("GEMINI_API_KEY")
        return GeminiLLMClient(api_key=api_key, model=model)

    if provider == "anthropic":
        from .anthropic_client import AnthropicLLMClient

        api_key = llm_cfg.get("api_key") or os.environ.get("ANTHROPIC_API_KEY")
        return AnthropicLLMClient(api_key=api_key, model=model)

    if provider == "ollama":
        from .ollama_client import OllamaLLMClient

        # Local models are slower and have smaller context windows than hosted ones.
        for name, value in (("RCA_MAX_TOOL_CALLS", "18"), ("RCA_EVIDENCE_CHARS", "2000"), ("RCA_MAX_SECONDS", "1800")):
            os.environ.setdefault(name, value)
        return OllamaLLMClient(model=model)

    raise LLMConfigError(f"unknown llm provider: {provider!r} (expected gemini, anthropic, or mock)")
