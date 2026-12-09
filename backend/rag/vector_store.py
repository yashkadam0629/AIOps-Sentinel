"""ChromaDB access layer.

Two collections with different trust levels:
* `knowledge`        - uploaded and human-reviewed documents (runbooks, guides)
* `incident_memory`  - one summary entry per resolved incident

Chroma's Python client is synchronous, so every call runs in a worker thread to
keep the event loop responsive.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from backend.config import Settings, get_settings
from backend.utils.logger import get_logger

logger = get_logger(__name__)

KNOWLEDGE_COLLECTION = "knowledge"
INCIDENT_MEMORY_COLLECTION = "incident_memory"
COLLECTIONS = (KNOWLEDGE_COLLECTION, INCIDENT_MEMORY_COLLECTION)


@dataclass
class VectorHit:
    id: str
    document: str
    metadata: dict[str, Any]
    similarity: float  # 1 - cosine distance, in [-1, 1]


class VectorStore:
    def __init__(self, client: Any, embedding_function: Any | None = None) -> None:
        self._client = client
        self._ef = embedding_function
        self._collections: dict[str, Any] = {}

    # ------------------------------------------------------------------ construction
    @classmethod
    def connect(cls, settings: Settings | None = None) -> VectorStore:
        import chromadb
        from chromadb.config import Settings as ChromaSettings

        settings = settings or get_settings()
        client = chromadb.HttpClient(host=settings.chroma_host, port=settings.chroma_port,
                                     settings=ChromaSettings(anonymized_telemetry=False))
        return cls(client)

    @classmethod
    def in_memory(cls, embedding_function: Any | None = None) -> VectorStore:
        import chromadb
        from chromadb.config import Settings as ChromaSettings

        from backend.rag.embeddings import HashEmbeddingFunction

        client = chromadb.EphemeralClient(settings=ChromaSettings(anonymized_telemetry=False, allow_reset=True))
        return cls(client, embedding_function or HashEmbeddingFunction())

    @property
    def client(self) -> Any:
        return self._client

    def _embedding_function(self) -> Any:
        if self._ef is None:
            from backend.rag.embeddings import build_embedding_function

            self._ef = build_embedding_function()
        return self._ef

    def collection(self, name: str) -> Any:
        if name not in COLLECTIONS:
            raise ValueError(f"unknown collection {name!r}")
        if name not in self._collections:
            self._collections[name] = self._client.get_or_create_collection(
                name=name, metadata={"hnsw:space": "cosine"}, embedding_function=self._embedding_function())
        return self._collections[name]

    # ------------------------------------------------------------------ operations
    async def upsert(self, name: str, ids: list[str], documents: list[str], metadatas: list[dict[str, Any]]) -> None:
        if not ids:
            return
        clean = [{k: v for k, v in m.items() if v is not None and isinstance(v, (str, int, float, bool))}
                 for m in metadatas]
        await asyncio.to_thread(self.collection(name).upsert, ids=ids, documents=documents, metadatas=clean)

    async def query(self, name: str, text: str, n_results: int = 5,
                    where: dict[str, Any] | None = None) -> list[VectorHit]:
        coll = self.collection(name)

        def _query() -> list[VectorHit]:
            count = coll.count()
            if count == 0:
                return []
            res = coll.query(query_texts=[text], n_results=min(n_results, count), where=where,
                             include=["documents", "metadatas", "distances"])
            hits = []
            for i, doc_id in enumerate(res["ids"][0]):
                hits.append(VectorHit(id=doc_id, document=res["documents"][0][i] or "",
                                      metadata=dict(res["metadatas"][0][i] or {}),
                                      similarity=round(1.0 - float(res["distances"][0][i]), 4)))
            return hits

        return await asyncio.to_thread(_query)

    async def delete_where(self, name: str, where: dict[str, Any]) -> None:
        await asyncio.to_thread(self.collection(name).delete, where=where)

    async def count(self, name: str) -> int:
        return await asyncio.to_thread(self.collection(name).count)

    async def ensure_collections(self) -> dict[str, int]:
        def _ensure() -> dict[str, int]:
            return {name: self.collection(name).count() for name in COLLECTIONS}

        return await asyncio.to_thread(_ensure)

    async def heartbeat(self) -> tuple[bool, str]:
        try:
            counts = await asyncio.wait_for(self.ensure_collections(), timeout=10)
        except Exception as exc:
            return False, f"unavailable: {type(exc).__name__}: {str(exc)[:120]}"
        return True, ", ".join(f"{name}={count}" for name, count in counts.items())

    async def reset_collection(self, name: str) -> None:
        def _reset() -> None:
            try:
                self._client.delete_collection(name)
            except Exception:
                pass
            self._collections.pop(name, None)
            self.collection(name)

        await asyncio.to_thread(_reset)


_store: VectorStore | None = None


def get_vector_store() -> VectorStore:
    global _store
    if _store is None:
        _store = VectorStore.connect()
    return _store


def set_vector_store(store: VectorStore | None) -> None:
    global _store
    _store = store
