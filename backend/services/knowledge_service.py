"""Knowledge-base ingestion: validate, store, parse, chunk, embed, index."""

from __future__ import annotations

import uuid
from pathlib import PurePath

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import DATA_DIR, get_settings
from backend.models import Document
from backend.models.enums import DocumentStatus, DocumentType
from backend.rag.document_loader import detect_type, load_pages, split_pages, title_from
from backend.rag.vector_store import KNOWLEDGE_COLLECTION, VectorStore
from backend.utils.exceptions import ConflictError, ValidationFailedError
from backend.utils.helpers import sha256_bytes
from backend.utils.logger import get_logger

logger = get_logger(__name__)
UPLOAD_DIR = DATA_DIR / "uploads"


async def ingest_document(
    session: AsyncSession,
    store: VectorStore,
    *,
    filename: str,
    data: bytes,
    title: str | None = None,
    doc_type: DocumentType = DocumentType.OTHER,
    uploaded_by: uuid.UUID | None = None,
    trusted: bool = True,
    cause_id: str | None = None,
) -> Document:
    settings = get_settings()
    if len(data) > settings.max_upload_bytes:
        raise ValidationFailedError(f"File exceeds the {settings.max_upload_mb} MB limit")
    safe_name = PurePath(filename).name[:200] or "upload"
    mime = detect_type(safe_name, data)
    digest = sha256_bytes(data)
    existing = await session.scalar(select(Document).where(Document.sha256 == digest))
    if existing is not None:
        raise ConflictError(f"This document is already indexed as '{existing.title}'",
                            details={"document_id": str(existing.id)})

    suffix = PurePath(safe_name).suffix.lower()
    stored_name = f"{uuid.uuid4().hex}{suffix}"
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    (UPLOAD_DIR / stored_name).write_bytes(data)

    doc = Document(title=title or safe_name, filename=safe_name, stored_name=stored_name, doc_type=doc_type,
                   mime_type=mime, sha256=digest, size_bytes=len(data), status=DocumentStatus.PROCESSING,
                   trusted=trusted, uploaded_by_id=uploaded_by)
    session.add(doc)
    await session.flush()

    try:
        pages = load_pages(safe_name, data)
        if not title:
            doc.title = title_from(safe_name, pages)[:200]
        chunks = split_pages(pages, markdown=suffix in {".md", ".markdown"})
        if not chunks:
            raise ValidationFailedError("No text could be extracted from the document")
        await store.upsert(
            KNOWLEDGE_COLLECTION,
            ids=[f"{doc.id}:{c.index}" for c in chunks],
            documents=[c.text for c in chunks],
            metadatas=[{"doc_id": str(doc.id), "title": doc.title, "filename": safe_name,
                        "doc_type": doc_type.value, "page": c.page or 0, "chunk_index": c.index,
                        "heading": c.heading or "", "trusted": trusted, "cause_id": cause_id or ""}
                       for c in chunks],
        )
        doc.chunk_count = len(chunks)
        doc.status = DocumentStatus.INDEXED
        logger.info("indexed %s (%d chunks)", safe_name, len(chunks))
    except ValidationFailedError as exc:
        doc.status = DocumentStatus.FAILED
        doc.error = exc.message
        await session.flush()
        raise
    except Exception as exc:
        doc.status = DocumentStatus.FAILED
        doc.error = f"{type(exc).__name__}: {exc}"[:1000]
        logger.exception("indexing failed for %s", safe_name)
    await session.flush()
    return doc


async def delete_document(session: AsyncSession, store: VectorStore, doc: Document) -> None:
    await store.delete_where(KNOWLEDGE_COLLECTION, {"doc_id": str(doc.id)})
    path = UPLOAD_DIR / doc.stored_name
    if path.exists():
        path.unlink()
    await session.delete(doc)
    await session.flush()


async def reindex_all(session: AsyncSession, store: VectorStore) -> int:
    """Re-embed every stored document (needed after changing EMBEDDING_PROVIDER)."""
    await store.reset_collection(KNOWLEDGE_COLLECTION)
    docs = (await session.scalars(select(Document).where(Document.status == DocumentStatus.INDEXED))).all()
    count = 0
    for doc in docs:
        path = UPLOAD_DIR / doc.stored_name
        if not path.exists():
            doc.status = DocumentStatus.FAILED
            doc.error = "stored file missing"
            continue
        data = path.read_bytes()
        pages = load_pages(doc.filename, data)
        chunks = split_pages(pages, markdown=doc.filename.lower().endswith((".md", ".markdown")))
        await store.upsert(KNOWLEDGE_COLLECTION, ids=[f"{doc.id}:{c.index}" for c in chunks],
                           documents=[c.text for c in chunks],
                           metadatas=[{"doc_id": str(doc.id), "title": doc.title, "filename": doc.filename,
                                       "doc_type": doc.doc_type.value, "page": c.page or 0,
                                       "chunk_index": c.index, "heading": c.heading or "",
                                       "trusted": doc.trusted, "cause_id": ""} for c in chunks])
        doc.chunk_count = len(chunks)
        count += 1
    await session.flush()
    return count
