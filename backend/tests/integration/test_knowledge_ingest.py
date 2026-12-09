from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.enums import DocumentStatus
from backend.rag.retriever import Retriever
from backend.rag.vector_store import KNOWLEDGE_COLLECTION, VectorStore
from backend.services.knowledge_service import ingest_document
from backend.utils.exceptions import ConflictError, ValidationFailedError

pytestmark = pytest.mark.db

TEXT = b"# Cache runbook\n\nWhen the session cache is unavailable, run clear_app_cache on auth-service.\n" * 3


async def test_ingest_indexes_and_deduplicates(session: AsyncSession) -> None:
    store = VectorStore.in_memory()
    await store.reset_collection(KNOWLEDGE_COLLECTION)
    doc = await ingest_document(session, store, filename="cache.md", data=TEXT)
    assert doc.status == DocumentStatus.INDEXED and doc.chunk_count >= 1
    assert doc.title == "Cache runbook"
    hits = await Retriever(store, min_similarity=0.0).search_documents("session cache unavailable auth-service")
    assert hits and hits[0].title == "Cache runbook"
    with pytest.raises(ConflictError):
        await ingest_document(session, store, filename="copy.md", data=TEXT)


async def test_ingest_rejects_oversized_and_fake_files(session: AsyncSession) -> None:
    store = VectorStore.in_memory()
    with pytest.raises(ValidationFailedError):
        await ingest_document(session, store, filename="big.txt", data=b"a" * (11 * 1024 * 1024))
    with pytest.raises(ValidationFailedError):
        await ingest_document(session, store, filename="fake.pdf", data=b"not really a pdf")
