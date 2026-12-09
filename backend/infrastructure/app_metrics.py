"""Prometheus metrics the backend exposes about itself at `/metrics`.

Prometheus (docker compose) scrapes these, so the platform's own API latency and
error rate are visible in Grafana alongside the monitored services.
"""

from __future__ import annotations

import time

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

HTTP_REQUESTS = Counter(
    "aiops_http_requests_total", "HTTP requests handled by the AIOps backend", ["method", "route", "status"]
)
HTTP_LATENCY = Histogram(
    "aiops_http_request_duration_seconds",
    "HTTP request latency of the AIOps backend",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
AGENT_RUNS = Counter("aiops_agent_runs_total", "Agent executions", ["agent", "status"])
AGENT_DURATION = Histogram(
    "aiops_agent_duration_seconds", "Agent execution time", ["agent"], buckets=(0.05, 0.1, 0.5, 1, 2, 5, 10, 30, 60)
)


class MetricsMiddleware(BaseHTTPMiddleware):
    """Records count and latency per route template (not per raw path, to keep cardinality low)."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.url.path == "/metrics":
            return await call_next(request)
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            route = request.scope.get("route")
            template = getattr(route, "path", "unmatched")
            HTTP_REQUESTS.labels(request.method, template, str(status_code)).inc()
            HTTP_LATENCY.labels(request.method, template).observe(time.perf_counter() - started)


async def metrics_endpoint(_: Request) -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
