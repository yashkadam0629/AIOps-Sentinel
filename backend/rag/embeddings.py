"""Embedding functions for ChromaDB.

* `onnx` (default): all-MiniLM-L6-v2 run locally through ONNX Runtime (Chroma's
  built-in default). Downloads about 80 MB once into ~/.cache/chroma; no API key, no PyTorch.
* `hash`: deterministic feature-hashing of words and word pairs. Fully offline and
  instant, but lexical rather than semantic. Used by the tests, and useful on
  machines without internet.
* `openai` / `gemini`: hosted embeddings, when you prefer them and have a key.

Keep one provider per vector store: switching providers requires re-indexing
(`python scripts/reindex.py`), because vectors from different models are not comparable.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any

from chromadb.api.types import Documents, EmbeddingFunction, Embeddings

from backend.config import Settings, get_settings
from backend.utils.exceptions import ServiceUnavailableError
from backend.utils.logger import get_logger

logger = get_logger(__name__)

_TOKEN = re.compile(r"[a-z0-9_]+")
_STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "is", "are", "was", "with", "by", "at",
         "be", "it", "this", "that", "from", "as"}


class HashEmbeddingFunction(EmbeddingFunction[Documents]):
    """Signed feature hashing (unigrams + bigrams), L2-normalised."""

    def __init__(self, dimensions: int = 512) -> None:
        self.dimensions = dimensions

    def __call__(self, input: Documents) -> Embeddings:  # noqa: A002 - Chroma's parameter name
        return [self._embed(text) for text in input]

    def _embed(self, text: str) -> list[float]:
        tokens = [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]
        features = tokens + [f"{a}_{b}" for a, b in zip(tokens, tokens[1:])]
        vector = [0.0] * self.dimensions
        for feature in features:
            digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "little") % self.dimensions
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign * (1.0 if "_" not in feature else 0.5)
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]

    @staticmethod
    def name() -> str:
        return "aiops_hash"

    def get_config(self) -> dict[str, Any]:
        return {"dimensions": self.dimensions}

    @staticmethod
    def build_from_config(config: dict[str, Any]) -> HashEmbeddingFunction:
        return HashEmbeddingFunction(int(config.get("dimensions", 512)))


def build_embedding_function(settings: Settings | None = None) -> EmbeddingFunction[Documents]:
    settings = settings or get_settings()
    provider = settings.embedding_provider
    if provider == "hash":
        return HashEmbeddingFunction()
    if provider == "openai":
        from chromadb.utils.embedding_functions import OpenAIEmbeddingFunction

        key = settings.openai_api_key.get_secret_value()
        if not key:
            raise ServiceUnavailableError("EMBEDDING_PROVIDER=openai but OPENAI_API_KEY is not set")
        return OpenAIEmbeddingFunction(api_key=key, model_name="text-embedding-3-small")
    if provider == "gemini":
        from chromadb.utils.embedding_functions import GoogleGenerativeAiEmbeddingFunction

        key = settings.google_api_key.get_secret_value()
        if not key:
            raise ServiceUnavailableError("EMBEDDING_PROVIDER=gemini but GOOGLE_API_KEY is not set")
        return GoogleGenerativeAiEmbeddingFunction(api_key=key)
    from chromadb.utils.embedding_functions import DefaultEmbeddingFunction

    return DefaultEmbeddingFunction()  # type: ignore[return-value]
