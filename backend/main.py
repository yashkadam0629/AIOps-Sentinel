"""FastAPI application entry point.

Run with `python run.py` (recommended, sets a Windows-compatible event loop) or
`uvicorn backend.main:app --loop backend.utils.event_loop:selector_loop_factory`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from backend import __version__
from backend.api import (
    admin,
    agents,
    analytics,
    approvals,
    auth,
    health,
    incidents,
    knowledge,
    monitoring,
    reports,
    simulation,
    websocket,
)
from backend.config import PROJECT_ROOT, get_settings
from backend.database import dispose_engine, init_engine
from backend.events.event_bus import get_event_bus
from backend.events.websocket_hub import get_hub
from backend.infrastructure.app_metrics import MetricsMiddleware, metrics_endpoint
from backend.llm.factory import get_llm
from backend.llm.usage import DatabaseUsageRecorder
from backend.main_limiter import limiter
from backend.orchestration.checkpointer import open_checkpointer
from backend.orchestration.runtime import Runtime, set_runtime
from backend.orchestration.workflow_manager import WorkflowManager, set_workflow_manager
from backend.rag.vector_store import get_vector_store
from backend.scheduler import get_scheduler
from backend.services.incident_service import persist_event, record_agent_execution
from backend.simulation import live_chaos
from backend.simulation.incident_simulator import get_simulation_engine
from backend.sources.live import live_telemetry
from backend.utils.exceptions import register_exception_handlers
from backend.utils.logger import get_logger, setup_logging

logger = get_logger("aiops")

FRONTEND_DIR = PROJECT_ROOT / "frontend"


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    setup_logging(settings.log_level, settings.log_json)
    logger.info("Starting %s %s (%s)", settings.app_name, __version__, settings.app_env)
    if settings.secret_key_is_default:
        logger.warning("SECRET_KEY is the default value. Run `python scripts/setup.py` before sharing this instance.")

    init_engine(settings, test=settings.is_test)
    llm = get_llm()
    if not settings.is_test:
        llm.add_usage_callback(DatabaseUsageRecorder())

    ok, detail = await get_vector_store().heartbeat()
    if ok:
        logger.info("ChromaDB ready (%s)", detail)
    else:
        logger.warning("ChromaDB not reachable (%s). Start it with docker compose.", detail)

    # Events: persist first (assigns the sequence number), then push to browsers.
    bus = get_event_bus()
    bus.subscribe(persist_event)
    bus.subscribe(get_hub().on_event)

    simulation = get_simulation_engine()
    simulation.live_trigger = live_chaos.trigger
    simulation.live_reset = live_chaos.reset
    runtime = Runtime(telemetry_factories={"synthetic": simulation.telemetry, "live": live_telemetry},
                      recorder=record_agent_execution)
    set_runtime(runtime)

    scheduler = get_scheduler()
    async with AsyncExitStack() as stack:
        try:
            saver = await stack.enter_async_context(open_checkpointer(settings, test=settings.is_test))
            manager = WorkflowManager(saver)
            set_workflow_manager(manager)
            await manager.recover()
            logger.info("Incident workflow ready")
        except Exception as exc:
            logger.error("Workflow engine unavailable (%s). Is PostgreSQL running and migrated?", exc)
        if settings.scheduler_enabled and not settings.is_test:
            scheduler.mode = await scheduler.active_mode()
            logger.info("Monitoring mode: %s", scheduler.mode)
            scheduler.start()
        yield
        await scheduler.stop()
        set_workflow_manager(None)

    bus.unsubscribe(persist_event)
    bus.unsubscribe(get_hub().on_event)
    await dispose_engine()
    logger.info("Shutdown complete")


def create_app() -> FastAPI:
    app = FastAPI(
        title="AIOps Sentinel API",
        version=__version__,
        description=(
            "Autonomous IT operations and incident response. Eight specialised agents, orchestrated with "
            "LangGraph, detect, investigate and remediate incidents, with human approval for risky actions.\n\n"
            "Authenticate with **POST /api/auth/login** (or the Authorize button) using a seeded user."
        ),
        lifespan=lifespan,
    )
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[arg-type]
    register_exception_handlers(app)
    app.add_middleware(SlowAPIMiddleware)
    app.add_middleware(MetricsMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)

    for module in (health, auth, incidents, simulation, approvals, monitoring, agents, reports, knowledge, analytics,
                   admin, websocket):
        app.include_router(module.router)
    app.add_route("/metrics", metrics_endpoint, include_in_schema=False)

    if (FRONTEND_DIR / "index.html").exists():
        app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
    else:

        @app.get("/", include_in_schema=False)
        async def _root() -> RedirectResponse:
            return RedirectResponse("/docs")

    return app


app = create_app()
