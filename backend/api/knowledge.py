"""Knowledge Base endpoints: upload, list, delete, semantic search, runbook review."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from sqlalchemy import select

from backend.config import get_settings
from backend.dependencies import SessionDep
from backend.main_limiter import limiter
from backend.memory.incident_memory import IncidentMemory
from backend.models import AuditLog, Document, RunbookDraft
from backend.models.enums import ActorType, DocumentType, RunbookStatus
from backend.rag.retriever import Retriever
from backend.rag.vector_store import get_vector_store
from backend.security.permissions import Admin, Approver, Operator, Viewer
from backend.services.knowledge_service import delete_document, ingest_document
from backend.utils.exceptions import ConflictError, NotFoundError, ValidationFailedError
from backend.utils.helpers import utcnow

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])


def _doc(d: Document) -> dict[str, Any]:
    return {"id": str(d.id), "title": d.title, "filename": d.filename, "doc_type": d.doc_type.value,
            "size_bytes": d.size_bytes, "chunk_count": d.chunk_count, "status": d.status.value, "trusted": d.trusted,
            "error": d.error, "created_at": d.created_at.isoformat()}


@router.post("/upload", status_code=201)
@limiter.limit("10/minute")
async def upload(request: Request, session: SessionDep, user: Operator, file: UploadFile = File(...),
                 title: str | None = Form(default=None), doc_type: DocumentType = Form(default=DocumentType.OTHER)
                 ) -> dict[str, Any]:
    limit = get_settings().max_upload_bytes
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise ValidationFailedError(f"File exceeds the {get_settings().max_upload_mb} MB limit")
    doc = await ingest_document(session, get_vector_store(), filename=file.filename or "upload", data=data,
                                title=(title or None), doc_type=doc_type, uploaded_by=user.id)
    session.add(AuditLog(actor_type=ActorType.USER, actor_id=user.email, action="knowledge.upload",
                         target=f"document:{doc.id}", params={"filename": doc.filename}, outcome=doc.status.value,
                         detail=doc.error or "", ts=utcnow()))
    await session.commit()
    return _doc(doc)


@router.get("/documents")
async def documents(session: SessionDep, _: Viewer) -> list[dict[str, Any]]:
    rows = (await session.scalars(select(Document).order_by(Document.created_at.desc()))).all()
    return [_doc(d) for d in rows]


@router.delete("/documents/{document_id}", status_code=204)
async def remove(document_id: uuid.UUID, session: SessionDep, user: Admin) -> None:
    doc = await session.get(Document, document_id)
    if doc is None:
        raise NotFoundError("Document not found")
    await delete_document(session, get_vector_store(), doc)
    session.add(AuditLog(actor_type=ActorType.USER, actor_id=user.email, action="knowledge.delete",
                         target=f"document:{document_id}", params={}, outcome="deleted", detail=doc.filename,
                         ts=utcnow()))
    await session.commit()


@router.get("/search")
async def search(_: Viewer, q: str = Query(min_length=2, max_length=500), k: int = Query(5, ge=1, le=20),
                 scope: str = Query("all", pattern="^(all|documents|incidents)$")) -> dict[str, Any]:
    store = get_vector_store()
    out: dict[str, Any] = {"query": q, "documents": [], "incidents": []}
    if scope in {"all", "documents"}:
        out["documents"] = [h.model_dump(mode="json") for h in await Retriever(store).search_documents(q, k=k)]
    if scope in {"all", "incidents"}:
        out["incidents"] = [h.model_dump(mode="json") for h in await IncidentMemory(store).similar(q, k=k)]
    return out


@router.get("/runbooks")
async def runbooks(session: SessionDep, _: Viewer, status: RunbookStatus | None = None) -> list[dict[str, Any]]:
    stmt = select(RunbookDraft).order_by(RunbookDraft.created_at.desc())
    if status:
        stmt = stmt.where(RunbookDraft.status == status)
    return [{"id": str(r.id), "title": r.title, "content": r.content, "status": r.status.value,
             "source_incident_id": str(r.source_incident_id) if r.source_incident_id else None,
             "created_at": r.created_at.isoformat()} for r in (await session.scalars(stmt)).all()]


@router.post("/runbooks/generate/{incident_id}", status_code=201)
async def generate_runbook(incident_id: str, session: SessionDep, _: Operator) -> dict[str, Any]:
    from backend.services.runbook_service import draft_runbook

    draft = await draft_runbook(session, incident_id)
    return {"id": str(draft.id), "title": draft.title, "status": draft.status.value, "content": draft.content}


@router.post("/runbooks/{runbook_id}/{decision}")
async def review_runbook(runbook_id: uuid.UUID, decision: str, session: SessionDep, user: Approver) -> dict[str, Any]:
    if decision not in {"approve", "reject"}:
        raise ValidationFailedError("decision must be approve or reject")
    draft = await session.get(RunbookDraft, runbook_id)
    if draft is None:
        raise NotFoundError("Runbook draft not found")
    if draft.status != RunbookStatus.PENDING_REVIEW:
        raise ConflictError(f"Runbook is already {draft.status.value}")
    draft.reviewed_by_id = user.id
    draft.reviewed_at = utcnow()
    if decision == "reject":
        draft.status = RunbookStatus.REJECTED
    else:
        doc = await ingest_document(session, get_vector_store(), filename=f"runbook-{draft.id.hex[:8]}.md",
                                    data=draft.content.encode("utf-8"), title=draft.title,
                                    doc_type=DocumentType.RUNBOOK, uploaded_by=user.id, trusted=True)
        draft.status = RunbookStatus.APPROVED
        draft.document_id = doc.id
    session.add(AuditLog(actor_type=ActorType.USER, actor_id=user.email, action=f"runbook.{decision}",
                         target=f"runbook:{runbook_id}", params={}, outcome=draft.status.value, detail=draft.title,
                         ts=utcnow()))
    await session.commit()
    return {"id": str(draft.id), "status": draft.status.value}
