"""Anthropic Claude via `langchain-anthropic` (pip install langchain-anthropic)."""

from __future__ import annotations

from typing import Any

from pydantic import SecretStr

from backend.llm.providers.langchain_chat import LangChainChatProvider
from backend.utils.exceptions import LLMNotConfiguredError


class AnthropicProvider(LangChainChatProvider):
    name = "anthropic"

    def __init__(self, model: str, api_key: SecretStr, **kwargs: Any) -> None:
        super().__init__(model, **kwargs)
        self._api_key = api_key

    def _build_model(self) -> Any:
        if not self._api_key.get_secret_value():
            raise LLMNotConfiguredError("ANTHROPIC_API_KEY is not set")
        try:
            from langchain_anthropic import ChatAnthropic
        except ImportError as exc:
            raise LLMNotConfiguredError("Install it with: pip install langchain-anthropic") from exc
        return ChatAnthropic(
            model=self.model,
            api_key=self._api_key,
            temperature=self.temperature,
            timeout=self.timeout_seconds,
        )

    async def health(self) -> tuple[bool, str]:
        if not self._api_key.get_secret_value():
            return False, "ANTHROPIC_API_KEY is not set"
        return True, f"anthropic:{self.model}"
