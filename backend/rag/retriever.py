"""Semantic retrieval over the knowledge base and incident memory.

Every result is returned as a `KnowledgeHit` marked `historical=True`: retrieved
material is context for the investigation, never proof of the current cause.
"""

from __future__ import annotations

import json

from backend.config import get_settings
from backend.memory.patterns import compare_patterns
from backend.rag.vector_store import INCIDENT_MEMORY_COLLECTION, KNOWLEDGE_COLLECTION, VectorStore
from backend.schemas.agent_schema import KnowledgeHit


class Retriever:
    def __init__(self, store: VectorStore, min_similarity: float | None = None) -> None:
        self.store = store
        self.min_similarity = get_settings().rag_min_similarity if min_similarity is None else min_similarity

    async def search_documents(self, query: str, k: int = 5, trusted_only: bool = True) -> list[KnowledgeHit]:
        where = {"trusted": True} if trusted_only else None
        hits = await self.store.query(KNOWLEDGE_COLLECTION, query, n_results=k * 3, where=where)
        results: list[KnowledgeHit] = []
        seen_docs: dict[str, int] = {}
        for h in hits:
            if h.similarity < self.min_similarity:
                continue
            doc_id = str(h.metadata.get("doc_id", h.id))
            if seen_docs.get(doc_id, 0) >= 2:  # at most two chunks per document
                continue
            seen_docs[doc_id] = seen_docs.get(doc_id, 0) + 1
            results.append(KnowledgeHit(
                source_type="document", ref_id=h.id, title=str(h.metadata.get("title", "Document")),
                snippet=h.document[:600], similarity=h.similarity,
                source=str(h.metadata.get("filename", "")), page=h.metadata.get("page") or None,
                root_cause=h.metadata.get("cause_id") or None,
            ))
            if len(results) >= k:
                break
        return results

    async def search_incidents(self, query: str, k: int = 5,
                               current_patterns: list[str] | None = None) -> list[KnowledgeHit]:
        hits = await self.store.query(INCIDENT_MEMORY_COLLECTION, query, n_results=k)
        results: list[KnowledgeHit] = []
        for h in hits:
            if h.similarity < self.min_similarity:
                continue
            meta = h.metadata
            steps = json.loads(meta.get("resolution_steps", "[]")) if meta.get("resolution_steps") else []
            past = json.loads(meta.get("error_patterns", "[]")) if meta.get("error_patterns") else []
            shared, differing = compare_patterns(current_patterns or [], past)
            results.append(KnowledgeHit(
                source_type="incident", ref_id=str(meta.get("incident_code", h.id)),
                title=str(meta.get("title", "Past incident")), snippet=h.document[:600], similarity=h.similarity,
                source=str(meta.get("incident_code", h.id)), root_cause=meta.get("root_cause_id") or None,
                resolution_steps=steps, shared_patterns=shared, differing_patterns=differing,
            ))
        return results
