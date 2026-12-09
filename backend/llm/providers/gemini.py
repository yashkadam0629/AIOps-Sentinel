"""Google Gemini via `langchain-google-genai` (pip install langchain-google-genai)."""

from __future__ import annotations

from typing import Any

from pydantic import SecretStr

from backend.llm.providers.langchain_chat import LangChainChatProvider
from backend.utils.exceptions import LLMNotConfiguredError


class GeminiProvider(LangChainChatProvider):
    name = "gemini"

    def __init__(self, model: str, api_key: SecretStr, **kwargs: Any) -> None:
        super().__init__(model, **kwargs)
        self._api_key = api_key

    def _build_model(self) -> Any:
        if not self._api_key.get_secret_value():
            raise LLMNotConfiguredError("GOOGLE_API_KEY is not set")
        try:
            from langchain_google_genai import ChatGoogleGenerativeAI
        except ImportError as exc:
            raise LLMNotConfiguredError("Install it with: pip install langchain-google-genai") from exc
        return ChatGoogleGenerativeAI(
            model=self.model,
            google_api_key=self._api_key.get_secret_value(),
            temperature=self.temperature,
            timeout=self.timeout_seconds,
        )

    async def health(self) -> tuple[bool, str]:
        if not self._api_key.get_secret_value():
            return False, "GOOGLE_API_KEY is not set"
        return True, f"gemini:{self.model}"
