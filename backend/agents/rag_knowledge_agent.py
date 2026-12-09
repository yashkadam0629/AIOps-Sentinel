"""Agent 3: RAG Knowledge.

Builds a search query from the alert and the strongest log patterns, then
retrieves runbooks and documentation from the `knowledge` collection and similar
resolved incidents from `incident_memory`.

Every hit becomes Evidence with `is_current=False` and no scoring signals.
History informs the Root Cause agent, which caps its influence at +0.15
confidence, but it can never establish the current cause on its own.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from backend.agents.base_agent import AgentContext, BaseAgent
from backend.memory.incident_memory import IncidentMemory
from backend.models.enums import EvidenceKind
from backend.rag.retriever import Retriever
from backend.rag.vector_store import VectorStore, get_vector_store
from backend.schemas.agent_schema import Evidence, IncidentAlert, LogCluster, RagOutput


class RagInput(BaseModel):
    alert: IncidentAlert
    log_patterns: list[LogCluster] = Field(default_factory=list)
    top_k: int = Field(default=4, ge=1, le=10)
    exclude_incident_code: str | None = None


class RagKnowledgeAgent(BaseAgent[RagInput, RagOutput]):
    name = "rag_knowledge"
    display_name = "RAG Knowledge Agent"
    responsibility = "Retrieves runbooks, documentation and similar past incidents, clearly marked as historical."

    def __init__(self, store: VectorStore | None = None) -> None:
        super().__init__()
        self._store = store

    @property
    def store(self) -> VectorStore:
        return self._store or get_vector_store()

    async def run(self, ctx: AgentContext, inp: RagInput) -> RagOutput:
        query = self.build_query(inp)
        templates = [c.template for c in inp.log_patterns if c.level in {"ERROR", "CRITICAL", "WARNING"}]
        retriever = Retriever(self.store)
        docs = await retriever.search_documents(query, k=inp.top_k)
        incidents = await IncidentMemory(self.store).similar(query, k=inp.top_k,
                                                             exclude_incident=inp.exclude_incident_code,
                                                             current_patterns=templates)

        evidence: list[Evidence] = []
        for hit in incidents:
            note = (f"; shares {len(hit.shared_patterns)} error pattern(s)" if hit.shared_patterns else
                    "; no identical error patterns")
            evidence.append(Evidence(
                kind=EvidenceKind.HISTORICAL, produced_by=self.name, service=inp.alert.service,
                source_ref=f"incident_memory:{hit.ref_id}",
                content=f"Past incident {hit.ref_id} '{hit.title}' (similarity {hit.similarity:.2f}) was caused by "
                        f"{hit.root_cause or 'unknown'}{note}. Historical context, not proof.",
                data={"similarity": hit.similarity, "root_cause": hit.root_cause,
                      "resolution_steps": hit.resolution_steps},
                weight=0.0, is_current=False,
            ))
        for hit in docs:
            evidence.append(Evidence(
                kind=EvidenceKind.DOCUMENT, produced_by=self.name, service=inp.alert.service,
                source_ref=f"knowledge:{hit.ref_id}",
                content=f"Documentation '{hit.title}' ({hit.source}{f', p.{hit.page}' if hit.page else ''}, "
                        f"similarity {hit.similarity:.2f})",
                data={"similarity": hit.similarity, "snippet": hit.snippet[:300]}, weight=0.0, is_current=False,
            ))

        if incidents or docs:
            parts = []
            if incidents:
                best = incidents[0]
                parts.append(f"Most similar past incident: {best.ref_id} ({best.root_cause}, similarity "
                             f"{best.similarity:.2f})")
            if docs:
                parts.append(f"Relevant documentation: {', '.join(dict.fromkeys(d.title for d in docs[:3]))}")
            summary = ". ".join(parts) + ". Treated as historical context only."
        else:
            summary = "No sufficiently similar documents or past incidents found."
        return RagOutput(query=query, hits=incidents + docs, evidence=evidence, summary=summary)

    @staticmethod
    def build_query(inp: RagInput) -> str:
        alert = inp.alert
        parts = [alert.description, f"{alert.incident_type or ''} on {alert.service or ''}"]
        errors = [c for c in inp.log_patterns if c.level in {"ERROR", "CRITICAL"}] or inp.log_patterns
        for c in errors[:3]:
            parts.append(c.sample_message[:200])
        return "\n".join(p for p in parts if p)

    def summarize(self, out: RagOutput) -> tuple[str, float | None, list[str]]:
        return out.summary, None, [e.key for e in out.evidence]
