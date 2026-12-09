"""Build the configured LLM provider. Only the selected provider needs a key."""

from __future__ import annotations

from backend.config import Settings, get_settings
from backend.llm.base import LLMProvider
from backend.llm.providers.anthropic import AnthropicProvider
from backend.llm.providers.gemini import GeminiProvider
from backend.llm.providers.mock import MockLLMProvider
from backend.llm.providers.ollama import OllamaProvider
from backend.llm.providers.openai import OpenAIProvider
from backend.utils.logger import get_logger

logger = get_logger(__name__)

# Used when LLM_MODEL is empty. Override in .env if your account uses another model.
DEFAULT_MODELS: dict[str, str] = {
    "mock": "mock-deterministic",
    "gemini": "gemini-2.5-flash",
    "openai": "gpt-4.1-mini",
    "anthropic": "claude-haiku-4-5",
    "ollama": "llama3.1",
}

_provider: LLMProvider | None = None


def build_provider(settings: Settings) -> LLMProvider:
    name = settings.llm_provider
    model = settings.llm_model or DEFAULT_MODELS[name]
    common = {"temperature": settings.llm_temperature, "timeout_seconds": settings.llm_timeout_seconds}

    if name == "gemini":
        return GeminiProvider(model, settings.google_api_key, **common)
    if name == "openai":
        return OpenAIProvider(model, settings.openai_api_key, **common)
    if name == "anthropic":
        return AnthropicProvider(model, settings.anthropic_api_key, **common)
    if name == "ollama":
        return OllamaProvider(model, settings.ollama_base_url, **common)
    return MockLLMProvider(model, **common)


def get_llm() -> LLMProvider:
    """Process-wide provider. Call `set_llm()` in tests to inject a mock."""
    global _provider
    if _provider is None:
        _provider = build_provider(get_settings())
        logger.info("LLM provider: %s (%s)", _provider.name, _provider.model)
    return _provider


def set_llm(provider: LLMProvider | None) -> None:
    global _provider
    _provider = provider
