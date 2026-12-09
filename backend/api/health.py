"""Health endpoint: reports every dependency the platform needs."""

from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, Response, status

from backend import __version__
from backend.config import get_settings
from backend.database import check_database
from backend.infrastructure.prometheus_client import PrometheusClient
from backend.llm.factory import get_llm
from backend.rag.vector_store import get_vector_store
from backend.schemas.common import ComponentHealth, HealthResponse
from backend.utils.helpers import utcnow

router = APIRouter(tags=["health"])

STARTED_AT = time.monotonic()


async def _llm_health() -> tuple[bool, str]:
    return await get_llm().health()


@router.get(
    "/api/health",
    response_model=HealthResponse,
    summary="Platform and dependency health",
    responses={503: {"model": HealthResponse, "description": "A required component is down"}},
)
async def health(response: Response) -> HealthResponse:
    """`ok` when everything is up, `degraded` when an optional component is down,
    `down` (HTTP 503) when PostgreSQL or ChromaDB is unavailable."""
    settings = get_settings()
    db, chroma, prom, llm = await asyncio.gather(
        check_database(),
        get_vector_store().heartbeat(),
        PrometheusClient().ready(),
        _llm_health(),
    )
    components = [
        ComponentHealth(name="postgresql", ok=db[0], required=True, detail=db[1]),
        ComponentHealth(name="chromadb", ok=chroma[0], required=True, detail=chroma[1]),
        ComponentHealth(name="prometheus", ok=prom[0], required=False, detail=prom[1]),
        ComponentHealth(name="llm", ok=llm[0], required=False, detail=llm[1]),
    ]
    if settings.secret_key_is_default:
        components.append(
            ComponentHealth(
                name="secret_key",
                ok=False,
                required=False,
                detail="SECRET_KEY is the default value; run python scripts/setup.py",
            )
        )

    if any(c.required and not c.ok for c in components):
        overall = "down"
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    elif all(c.ok for c in components):
        overall = "ok"
    else:
        overall = "degraded"

    return HealthResponse(
        status=overall,
        app=settings.app_name,
        version=__version__,
        environment=settings.app_env,
        time=utcnow(),
        uptime_seconds=round(time.monotonic() - STARTED_AT, 1),
        components=components,
    )
