"""Rebuild the vector index after changing EMBEDDING_PROVIDER.

Re-embeds every stored document and rebuilds incident memory from PostgreSQL
(sample history is re-added by seed_knowledge.py).

    python scripts/reindex.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.config import get_settings  # noqa: E402
from backend.database import dispose_engine, get_session_factory, init_engine  # noqa: E402
from backend.rag.vector_store import INCIDENT_MEMORY_COLLECTION, get_vector_store  # noqa: E402
from backend.services.knowledge_service import reindex_all  # noqa: E402
from backend.utils.logger import get_logger, setup_logging  # noqa: E402

logger = get_logger("reindex")


async def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    init_engine(settings)
    store = get_vector_store()
    try:
        async with get_session_factory()() as session:
            count = await reindex_all(session, store)
            await session.commit()
        await store.reset_collection(INCIDENT_MEMORY_COLLECTION)
        try:
            from backend.services.incident_service import rebuild_incident_memory
        except ImportError:
            rebuild_incident_memory = None  # type: ignore[assignment]
        if rebuild_incident_memory is not None:
            async with get_session_factory()() as session:
                restored = await rebuild_incident_memory(session, store)
            logger.info("Rebuilt incident memory from %d resolved incidents", restored)
        logger.info("Re-indexed %d documents with EMBEDDING_PROVIDER=%s. Run scripts/seed_knowledge.py to restore "
                    "the sample incident history.", count, settings.embedding_provider)
    finally:
        await dispose_engine()


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]
    asyncio.run(main())
