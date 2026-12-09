"""Live-mode fault injection: flips real chaos switches in the ShopStack containers."""

from __future__ import annotations

from typing import Any

import httpx

from backend.infrastructure.health_checker import admin_base
from backend.models.enums import DeploymentStatus, Severity
from backend.sources.live import record_deployment

# scenario -> (service, chaos switch)
SCENARIO_FAULTS: dict[str, tuple[str, str]] = {
    "payment_http_500": ("payment-api", "config_error"),
    "db_pool_exhaustion": ("payment-api", "pool_leak"),
    "high_cpu": ("orders-api", "cpu_burn"),
    "memory_exhaustion": ("orders-api", "memory_leak"),
    "slow_api": ("auth-service", "slow_cache"),
    "auth_failure": ("auth-service", "auth_keys_broken"),
    "disk_exhaustion": ("orders-api", "disk_fill"),
    "network_failure": ("payment-api", "network_partition"),
    "third_party_timeout": ("payment-gateway", "gateway_down"),
    "failed_deployment": ("payment-api", "bad_release"),
}
SHOPSTACK = ("payment-api", "orders-api", "auth-service", "payment-gateway")


async def trigger(scenario: str, severity: Severity) -> dict[str, Any]:
    service, fault = SCENARIO_FAULTS[scenario]
    base = admin_base(service)
    if base is None:
        raise RuntimeError(f"no admin endpoint for {service}")
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(f"{base}/chaos/{fault}")
        response.raise_for_status()
    if scenario == "failed_deployment":
        await record_deployment(service, "v2.4.1", "v2.4.0", DeploymentStatus.SUCCEEDED, "ci",
                                "Release 2.4.1: new card tokenisation flow")
    return {"service": service, "fault": fault, "note": "live fault; detection follows the next Prometheus scrapes"}


async def reset() -> dict[str, Any]:
    results: dict[str, Any] = {}
    async with httpx.AsyncClient(timeout=10) as client:
        for service in SHOPSTACK:
            base = admin_base(service)
            if base is None:
                continue
            try:
                response = await client.post(f"{base}/chaos-reset")
                results[service] = response.status_code
            except httpx.HTTPError as exc:
                results[service] = type(exc).__name__
    return results
