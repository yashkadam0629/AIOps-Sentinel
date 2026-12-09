from __future__ import annotations

import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.db


async def test_health_reports_components(client: AsyncClient) -> None:
    response = await client.get("/api/health")
    body = response.json()
    names = {c["name"]: c for c in body["components"]}
    assert names["postgresql"]["ok"] is True
    assert names["chromadb"]["ok"] is True  # in-memory store in tests
    assert names["llm"]["detail"].startswith("mock")
    # Prometheus is optional: when it is down the status is degraded, not down.
    assert body["status"] in {"ok", "degraded"}
    assert response.status_code == 200


async def test_unknown_route_uses_error_shape(client: AsyncClient) -> None:
    response = await client.get("/api/does-not-exist")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "http_404"


async def test_metrics_endpoint_counts_requests(client: AsyncClient) -> None:
    await client.get("/api/health")
    metrics = (await client.get("/metrics")).text
    assert 'aiops_http_requests_total{method="GET",route="/api/health"' in metrics


async def test_openapi_docs_available(client: AsyncClient) -> None:
    spec = (await client.get("/openapi.json")).json()
    assert "/api/health" in spec["paths"]
