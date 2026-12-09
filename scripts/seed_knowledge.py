"""Load the sample knowledge base and incident history.

* Indexes every document in sample_data/documents (runbooks, architecture notes).
* Records the past incidents in sample_data/incidents/past_incidents.json as
  resolved incidents in PostgreSQL, with root cause and actions, and adds each to
  the incident-memory collection in ChromaDB.

Idempotent: documents are deduplicated by content hash, incidents by code.

    python scripts/seed_knowledge.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from backend.config import get_settings  # noqa: E402
from backend.database import dispose_engine, get_session_factory, init_engine  # noqa: E402
from backend.memory.incident_memory import IncidentMemory, IncidentMemoryRecord  # noqa: E402
from backend.models import Incident, IncidentService, RemediationAction, RootCauseAnalysis, Service  # noqa: E402
from backend.models.enums import (  # noqa: E402
    ActionStatus,
    ActionTier,
    DocumentType,
    IncidentStatus,
    RunMode,
    ServiceImpact,
    Severity,
)
from backend.rag.vector_store import VectorStore, get_vector_store  # noqa: E402
from backend.remediation.registry import get_action  # noqa: E402
from backend.services.knowledge_service import ingest_document  # noqa: E402
from backend.utils.exceptions import AIOpsError, ConflictError  # noqa: E402
from backend.utils.helpers import utcnow  # noqa: E402
from backend.utils.logger import get_logger, setup_logging  # noqa: E402

logger = get_logger("seed-knowledge")
DOCS = ROOT / "sample_data" / "documents"
INCIDENTS = ROOT / "sample_data" / "incidents" / "past_incidents.json"

DOC_TYPES = {
    "runbook": DocumentType.RUNBOOK,
    "architecture": DocumentType.INFRASTRUCTURE,
}


async def seed_documents(session: AsyncSession, store: VectorStore) -> int:
    added = 0
    for path in sorted(DOCS.glob("*")):
        if path.suffix.lower() not in {".md", ".txt", ".pdf"}:
            continue
        doc_type = next((t for k, t in DOC_TYPES.items() if k in path.stem), DocumentType.OTHER)
        try:
            await ingest_document(session, store, filename=path.name, data=path.read_bytes(), doc_type=doc_type)
            added += 1
        except ConflictError:
            logger.info("document already indexed: %s", path.name)
    return added


async def seed_incidents(session: AsyncSession, store: VectorStore) -> int:
    memory = IncidentMemory(store)
    services = {s.name: s for s in (await session.scalars(select(Service))).all()}
    added = 0
    for item in json.loads(INCIDENTS.read_text(encoding="utf-8")):
        existing = await session.scalar(select(Incident).where(Incident.code == item["incident_code"]))
        if existing is None:
            detected = utcnow() - timedelta(days=item["days_ago"], hours=3)
            resolved = detected + timedelta(minutes=item["resolution_minutes"])
            service = services.get(item["service"])
            existing = Incident(
                code=item["incident_code"], title=item["title"], description=item["root_cause"],
                incident_type="HISTORICAL", severity=Severity(item["severity"]), status=IncidentStatus.RESOLVED,
                mode=RunMode.LIVE, detected_at=detected, acknowledged_at=detected + timedelta(minutes=2),
                resolved_at=resolved, primary_service_id=service.id if service else None,
                root_cause_summary=item["root_cause"][:300], confidence=0.9,
            )
            session.add(existing)
            await session.flush()
            if service:
                session.add(IncidentService(incident_id=existing.id, service_id=service.id,
                                            impact=ServiceImpact.PRIMARY))
            session.add(RootCauseAnalysis(incident_id=existing.id, primary_cause=item["root_cause"][:120],
                                          confidence=0.9, sufficient_evidence=True,
                                          investigation_summary=item["root_cause"]))
            for action in item["actions"]:
                action_id = action.split(" ")[0]
                try:
                    tier = get_action(action_id).tier
                except AIOpsError:
                    continue  # code fixes are recorded in memory only
                session.add(RemediationAction(incident_id=existing.id, action_id=action_id, tier=tier,
                                              target_service=item["service"], status=ActionStatus.SUCCEEDED,
                                              attempts=1, verified=True, executed_at=resolved - timedelta(minutes=3),
                                              finished_at=resolved - timedelta(minutes=2),
                                              result={"detail": action}))
            added += 1
        await memory.remember(IncidentMemoryRecord(
            incident_id=str(existing.id), incident_code=item["incident_code"], title=item["title"],
            service=item["service"], severity=item["severity"], error_patterns=item["error_patterns"],
            root_cause_id=item["root_cause_id"], root_cause=item["root_cause"], actions=item["actions"],
            outcome=item["outcome"], resolution_seconds=item["resolution_minutes"] * 60,
            preventive=item.get("preventive", []), source="seed",
        ))
    return added


async def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    init_engine(settings)
    store = get_vector_store()
    try:
        async with get_session_factory()() as session:
            docs = await seed_documents(session, store)
            incidents = await seed_incidents(session, store)
            await session.commit()
        counts = await store.ensure_collections()
        logger.info("Seeded %d new documents and %d new past incidents; collections: %s", docs, incidents, counts)
    finally:
        await dispose_engine()


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]
    _ = ActionTier  # imported for type clarity in seeded rows
    asyncio.run(main())
