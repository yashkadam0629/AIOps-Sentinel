"""Shared implementation for providers backed by a LangChain chat model.

Gemini, OpenAI, Anthropic and Ollama differ only in how the chat model is built;
sending messages and reading token usage is the same for all of them.
"""

from __future__ import annotations

from typing import Any

from backend.llm.base import LLMProvider, RawCompletion


class LangChainChatProvider(LLMProvider):
    """Subclasses implement `_build_model()`; the model is created lazily on first use."""

    def __init__(self, model: str, **kwargs: Any) -> None:
        super().__init__(model, **kwargs)
        self._chat_model: Any = None

    def _build_model(self) -> Any:  # pragma: no cover - overridden
        raise NotImplementedError

    @property
    def chat_model(self) -> Any:
        if self._chat_model is None:
            self._chat_model = self._build_model()
        return self._chat_model

    async def _complete(self, system: str, prompt: str, *, json_mode: bool, max_tokens: int) -> RawCompletion:
        from langchain_core.messages import HumanMessage, SystemMessage

        messages = [SystemMessage(content=system), HumanMessage(content=prompt)] if system else [
            HumanMessage(content=prompt)
        ]
        result = await self.chat_model.ainvoke(messages, max_tokens=max_tokens)
        content = result.content
        if isinstance(content, list):  # some providers return content blocks
            content = "".join(
                block.get("text", "") if isinstance(block, dict) else str(block) for block in content
            )
        usage = getattr(result, "usage_metadata", None) or {}
        return RawCompletion(
            text=str(content),
            prompt_tokens=int(usage.get("input_tokens", 0)),
            completion_tokens=int(usage.get("output_tokens", 0)),
        )
