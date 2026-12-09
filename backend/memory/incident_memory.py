"""Incident memory: what the platform learns from resolved incidents.

Structured records live in PostgreSQL (incidents, root_cause_analyses,
remediation_actions, ...). This module adds the *semantic* side: one ChromaDB
entry per incident summarising service, error patterns, cause, actions and
outcome, so future investigations can retrieve similar cases.

This is retrieval-based learning. The underlying LLM is never trained.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from backend.memory.patterns import compare_patterns  # noqa: F401  (re-exported)
from backend.rag.retriever import Retriever
from backend.rag.vector_store import INCIDENT_MEMORY_COLLECTION, VectorStore
from backend.schemas.agent_schema import KnowledgeHit


@dataclass
class IncidentMemoryRecord:
    incident_id: str
    incident_code: str
    title: str
    service: str
    severity: str
    error_patterns: list[str]
    root_cause_id: str
    root_cause: str
    actions: list[str]
    outcome: str  # resolved | escalated | failed
    resolution_seconds: float | None
    preventive: list[str] = field(default_factory=list)
    resolution_steps: list[str] = field(default_factory=list)
    source: str = "platform"  # platform | seed

    def document(self) -> str:
        """Text that gets embedded. Written in plain language so semantic search matches symptoms."""
        lines = [
            f"Incident {self.incident_code}: {self.title}",
            f"Service: {self.service}. Severity: {self.severity}.",
            "Error patterns: " + "; ".join(self.error_patterns[:6]),
            f"Root cause: {self.root_cause}.",
            "Actions taken: " + ("; ".join(self.actions) if self.actions else "none"),
            f"Outcome: {self.outcome}"
            + (f" after {self.resolution_seconds / 60:.0f} minutes." if self.resolution_seconds else "."),
        ]
        if self.preventive:
            lines.append("Prevention: " + "; ".join(self.preventive))
        return "\n".join(lines)


class IncidentMemory:
    def __init__(self, store: VectorStore) -> None:
        self.store = store
        self.retriever = Retriever(store)

    async def remember(self, record: IncidentMemoryRecord) -> None:
        await self.store.upsert(
            INCIDENT_MEMORY_COLLECTION,
            ids=[record.incident_id],
            documents=[record.document()],
            metadatas=[{
                "incident_id": record.incident_id, "incident_code": record.incident_code, "title": record.title,
                "service": record.service, "severity": record.severity, "root_cause_id": record.root_cause_id,
                "root_cause": record.root_cause, "outcome": record.outcome,
                "resolution_seconds": record.resolution_seconds or 0.0,
                "error_patterns": json.dumps(record.error_patterns[:10]),
                "resolution_steps": json.dumps(record.resolution_steps or record.actions),
                "source": record.source,
            }],
        )

    async def forget(self, incident_id: str) -> None:
        await self.store.delete_where(INCIDENT_MEMORY_COLLECTION, {"incident_id": incident_id})

    async def similar(self, query: str, k: int = 5, exclude_incident: str | None = None,
                      current_patterns: list[str] | None = None) -> list[KnowledgeHit]:
        hits = await self.retriever.search_incidents(query, k=k + 1, current_patterns=current_patterns)
        return [h for h in hits if h.ref_id != exclude_incident][:k]

    async def count(self) -> int:
        return await self.store.count(INCIDENT_MEMORY_COLLECTION)


__all__ = ["IncidentMemory", "IncidentMemoryRecord", "compare_patterns"]
