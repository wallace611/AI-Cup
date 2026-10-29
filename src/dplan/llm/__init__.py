"""LLM access through one interface; the provider is chosen in config/settings.yaml."""

from dplan.llm.base import (
    LLMCall,
    LLMClient,
    LLMConfigError,
    LLMError,
    LLMResponseError,
    LLMResult,
)
from dplan.settings import LLMSettings


def make_client(settings: LLMSettings) -> LLMClient:
    """The configured provider's client. Raises LLMConfigError when it cannot be built."""
    if settings.provider == "gemini":
        from dplan.llm.gemini import GeminiClient

        return GeminiClient.from_settings(settings)
    if settings.provider == "openai":
        from dplan.llm.openai import OpenAIClient

        return OpenAIClient.from_settings(settings)
    raise LLMConfigError(f"unknown llm.provider {settings.provider!r}")


__all__ = [
    "LLMCall",
    "LLMClient",
    "LLMConfigError",
    "LLMError",
    "LLMResponseError",
    "LLMResult",
    "make_client",
]
