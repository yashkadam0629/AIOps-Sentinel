"""LangGraph checkpoint storage in PostgreSQL.

Every step of an incident graph is checkpointed under the incident's thread id,
which is what lets a workflow paused for human approval resume after the server
restarts. The saver creates its own tables (`checkpoints`, `checkpoint_writes`, ...)
the first time `setup()` runs; they live beside the application tables but are
managed by LangGraph, not Alembic.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from backend.config import Settings, get_settings
from backend.utils.logger import get_logger

logger = get_logger(__name__)


@asynccontextmanager
async def open_checkpointer(settings: Settings | None = None, *, test: bool = False) -> AsyncIterator[AsyncPostgresSaver]:
    """Yield a ready-to-use saver; tables are created on first use."""
    settings = settings or get_settings()
    async with AsyncPostgresSaver.from_conn_string(settings.psycopg_conninfo(test=test)) as saver:
        await saver.setup()
        logger.debug("LangGraph checkpointer ready")
        yield saver
