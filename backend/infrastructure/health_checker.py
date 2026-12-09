"""HTTP health checks against service health endpoints."""

from __future__ import annotations

import time
from typing import Any

import httpx

from backend.simulation.topology import DEFAULT_TOPOLOGY


async def check(service: str, timeout: float = 3.0) -> dict[str, Any]:
    info = DEFAULT_TOPOLOGY.services.get(service)
    if info is None or not info.health_url:
        return {"service": service, "reachable": False, "detail": "no health endpoint configured"}
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(info.health_url)
        body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
        return {"service": service, "reachable": True, "status_code": response.status_code,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1), "version": body.get("version"),
                "flags": body.get("flags", [])}
    except Exception as exc:
        return {"service": service, "reachable": False, "detail": type(exc).__name__}


def admin_base(service: str) -> str | None:
    info = DEFAULT_TOPOLOGY.services.get(service)
    if info is None or not info.health_url:
        return None
    return info.health_url.rsplit("/health", 1)[0]
