"""Local models through Ollama via `langchain-ollama` (pip install langchain-ollama)."""

from __future__ import annotations

from typing import Any

import httpx

from backend.llm.base import RawCompletion
from backend.llm.providers.langchain_chat import LangChainChatProvider
from backend.utils.exceptions import LLMNotConfiguredError


class OllamaProvider(LangChainChatProvider):
    name = "ollama"

    def __init__(self, model: str, base_url: str, **kwargs: Any) -> None:
        super().__init__(model, **kwargs)
        self._base_url = base_url.rstrip("/")

    def _build_model(self) -> Any:
        try:
            from langchain_ollama import ChatOllama
        except ImportError as exc:
            raise LLMNotConfiguredError("Install it with: pip install langchain-ollama") from exc
        return ChatOllama(model=self.model, base_url=self._base_url, temperature=self.temperature)

    async def _complete(self, system: str, prompt: str, *, json_mode: bool, max_tokens: int) -> RawCompletion:
        # ChatOllama uses `num_predict` (not `max_tokens`) and supports a native JSON mode.
        from langchain_core.messages import HumanMessage, SystemMessage

        model = self.chat_model.bind(num_predict=max_tokens, format="json" if json_mode else "")
        result = await model.ainvoke([SystemMessage(content=system), HumanMessage(content=prompt)])
        usage = getattr(result, "usage_metadata", None) or {}
        return RawCompletion(
            text=str(result.content),
            prompt_tokens=int(usage.get("input_tokens", 0)),
            completion_tokens=int(usage.get("output_tokens", 0)),
        )

    async def health(self) -> tuple[bool, str]:
        try:
            async with httpx.AsyncClient(timeout=3) as client:
                response = await client.get(f"{self._base_url}/api/tags")
                response.raise_for_status()
                models = [m.get("name", "") for m in response.json().get("models", [])]
        except Exception as exc:
            return False, f"Ollama unreachable at {self._base_url}: {type(exc).__name__}"
        if not any(name.split(":")[0] == self.model.split(":")[0] for name in models):
            return False, f"model {self.model} not pulled (run: ollama pull {self.model})"
        return True, f"ollama:{self.model}"
