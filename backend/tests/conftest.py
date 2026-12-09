"""Shared pytest fixtures.

* Tests run with APP_ENV=test and the mock LLM, so no API key is ever used.
* Tests marked `db` use the PostgreSQL test database (POSTGRES_TEST_DB). They are
  skipped automatically when it is unreachable or not migrated.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import AsyncIterator

os.environ["APP_ENV"] = "test"
os.environ["LLM_PROVIDER"] = "mock"
os.environ["EMBEDDING_PROVIDER"] = "hash"

import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from backend.config import get_settings  # noqa: E402
from backend.database import dispose_engine, get_session_factory, init_engine  # noqa: E402
from backend.llm.factory import set_llm  # noqa: E402
from backend.llm.providers.mock import MockLLMProvider  # noqa: E402
from backend.rag.vector_store import VectorStore, set_vector_store  # noqa: E402

get_settings.cache_clear()

if sys.platform == "win32":
    # psycopg (LangGraph checkpointer) needs a selector loop on Windows.
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]


@pytest.fixture(scope="session")
def mock_llm() -> MockLLMProvider:
    provider = MockLLMProvider()
    set_llm(provider)
    return provider


@pytest.fixture(scope="session")
def vector_store() -> VectorStore:
    store = VectorStore.in_memory()
    set_vector_store(store)
    return store


async def _test_db_ready() -> tuple[bool, str]:
    engine = init_engine(get_settings(), test=True)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT version_num FROM alembic_version"))
        return True, ""
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


@pytest.fixture(scope="session")
async def db_ready() -> AsyncIterator[None]:
    ok, reason = await _test_db_ready()
    if not ok:
        await dispose_engine()
        pytest.skip(
            "PostgreSQL test database not available or not migrated "
            f"({reason[:120]}). Start docker compose and run: "
            "AIOPS_MIGRATE_TEST_DB=1 alembic upgrade head"
        )
    yield
    await dispose_engine()


@pytest.fixture
async def session(db_ready: None) -> AsyncIterator[AsyncSession]:
    """A session whose work is rolled back after the test."""
    async with get_session_factory()() as s:
        try:
            yield s
        finally:
            await s.rollback()


@pytest.fixture
async def client(db_ready: None, mock_llm: MockLLMProvider, vector_store: VectorStore) -> AsyncIterator[AsyncClient]:
    from backend.main import create_app

    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
