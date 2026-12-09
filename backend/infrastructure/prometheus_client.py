"""Async client for the Prometheus HTTP API.

Named `prometheus_client.py` per the project layout; it wraps Prometheus' query
API and is unrelated to the `prometheus_client` exporter library, which is
imported under an alias wherever it is needed.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx

from backend.config import get_settings
from backend.utils.exceptions import ServiceUnavailableError
from backend.utils.logger import get_logger

logger = get_logger(__name__)


class PrometheusClient:
    def __init__(self, base_url: str | None = None, timeout: float = 5.0) -> None:
        self.base_url = (base_url or get_settings().prometheus_url).rstrip("/")
        self.timeout = timeout

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(f"{self.base_url}{path}", params=params)
                response.raise_for_status()
                payload: dict[str, Any] = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ServiceUnavailableError(f"Prometheus request failed: {type(exc).__name__}") from exc
        if payload.get("status") != "success":
            raise ServiceUnavailableError(f"Prometheus error: {payload.get('error', 'unknown')}")
        return payload["data"]

    async def query(self, promql: str, at: datetime | None = None) -> list[dict[str, Any]]:
        """Instant query. Returns the `result` list of the Prometheus response."""
        params: dict[str, Any] = {"query": promql}
        if at is not None:
            params["time"] = at.timestamp()
        data = await self._get("/api/v1/query", params)
        return list(data.get("result", []))

    async def query_range(
        self, promql: str, start: datetime, end: datetime, step_seconds: int = 15
    ) -> list[dict[str, Any]]:
        data = await self._get(
            "/api/v1/query_range",
            {"query": promql, "start": start.timestamp(), "end": end.timestamp(), "step": step_seconds},
        )
        return list(data.get("result", []))

    async def ready(self) -> tuple[bool, str]:
        try:
            async with httpx.AsyncClient(timeout=3) as client:
                response = await client.get(f"{self.base_url}/-/ready")
            if response.status_code == 200:
                targets = await self._get("/api/v1/targets", {"state": "active"})
                active = targets.get("activeTargets", [])
                up = sum(1 for t in active if t.get("health") == "up")
                return True, f"ready, {up}/{len(active)} scrape targets up"
            return False, f"not ready (HTTP {response.status_code})"
        except Exception as exc:
            return False, f"unreachable: {type(exc).__name__}"
