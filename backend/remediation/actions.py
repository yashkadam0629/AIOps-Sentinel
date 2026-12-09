"""The allow-listed remediation actions.

Each function receives the infrastructure backend for the current run mode
(Docker + admin endpoints when live, the simulator when synthetic), the target
service and validated parameters. It returns {"ok": bool, "detail": str, ...}.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.models.enums import ActionTier
from backend.remediation.registry import register
from backend.sources.base import InfraBackend

RECOVERY_SCRIPTS = Literal[
    "restore_config", "rotate_signing_key", "cleanup_disk", "reset_network_route", "enable_payment_fallback"
]


class NoParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScaleParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    replicas: int = Field(default=3, ge=1, le=6)  # hard upper bound; policy may narrow it further


class ScriptParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    script: RECOVERY_SCRIPTS  # only named, pre-written scripts can run


# ----------------------------------------------------------------- read-only diagnostics
@register("health_check", tier=ActionTier.READ_ONLY, description="Call the service health endpoint",
          params=NoParams, timeout_seconds=10, max_retries=2, expected_outcome="Current health status")
async def health_check(infra: InfraBackend, target: str, params: dict[str, Any]) -> dict[str, Any]:
    result = await infra.health(target)
    return {"ok": True, "detail": f"{target} healthy={result.get('healthy')}", "data": result}


@register("check_db_connectivity", tier=ActionTier.READ_ONLY,
          description="Open a database connection from the service and run SELECT 1",
          params=NoParams, timeout_seconds=15, max_retries=1, expected_outcome="Connectivity and pool status")
async def check_db_connectivity(infra: InfraBackend, target: str, params: dict[str, Any]) -> dict[str, Any]:
    result = await infra.db_connectivity(target)
    return {"ok": True, "detail": result.get("detail", ""), "data": result}


@register("query_metrics_snapshot", tier=ActionTier.READ_ONLY, description="Read current metrics for the service",
          params=NoParams, timeout_seconds=10, max_retries=1, expected_outcome="Current metric values")
async def query_metrics_snapshot(infra: InfraBackend, target: str, params: dict[str, Any]) -> dict[str, Any]:
    result = await infra.health(target)
    return {"ok": True, "detail": f"metrics read for {target}", "data": result}


# ----------------------------------------------------------------- low-risk recovery
@register("clear_app_cache", tier=ActionTier.LOW_RISK, description="Flush the service's in-process cache",
          params=NoParams, timeout_seconds=20,
          risks=("Short latency increase while the cache warms up",),
          expected_outcome="Cache rebuilt from source; stale or broken cache connections dropped")
async def clear_app_cache(infra: InfraBackend, target: str, params: dict[str, Any]) -> dict[str, Any]:
    return await infra.apply("clear_app_cache", target, params)


@register("reset_db_pool", tier=ActionTier.LOW_RISK, description="Close and recreate the database connection pool",
          params=NoParams, timeout_seconds=20,
          risks=("In-flight queries on leaked connections are cancelled",),
          expected_outcome="Pool returns to normal usage; checkout timeouts stop")
async def reset_db_pool(infra: InfraBackend, target: str, params: dict[str, Any]) -> dict[str, Any]:
    return await infra.apply("reset_db_pool", target, params)


# ----------------------------------------------------------------- high-risk recovery
@register("restart_container", tier=ActionTier.HIGH_RISK, description="Restart the service container",
          params=NoParams, timeout_seconds=60,
          risks=("Requests in flight on this instance fail during the restart",
                 "If the cause is external, errors return after the restart"),
          expected_outcome="Fresh process: memory, threads and connections reset")
async def restart_container(infra: InfraBackend, target: str, params: dict[str, Any]) -> dict[str, Any]:
    return await infra.apply("restart_container", target, params)


@register("scale_service", tier=ActionTier.HIGH_RISK, description="Change the number of replicas within limits",
          params=ScaleParams, timeout_seconds=60, rollback_id="scale_service",
          risks=("Higher resource usage on the host", "Does not fix a defect, only spreads load"),
          expected_outcome="Load spread across more replicas; CPU and latency fall")
async def scale_service(infra: InfraBackend, target: str, params: dict[str, Any]) -> dict[str, Any]:
    return await infra.apply("scale_service", target, params)


@register("rollback_deployment", tier=ActionTier.HIGH_RISK, description="Redeploy the previous version",
          params=NoParams, timeout_seconds=90, rollback_id="rollback_deployment",
          risks=("Features shipped in the new release are withdrawn", "Schema changes may not be backward compatible"),
          expected_outcome="Previous known-good build serves traffic; new-build errors stop")
async def rollback_deployment(infra: InfraBackend, target: str, params: dict[str, Any]) -> dict[str, Any]:
    return await infra.apply("rollback_deployment", target, params)


@register("run_recovery_script", tier=ActionTier.HIGH_RISK, description="Run one named, pre-written recovery script",
          params=ScriptParams, timeout_seconds=60,
          risks=("Script changes runtime state of the service (config, keys, routes or files)",),
          expected_outcome="The specific fault the script targets is corrected")
async def run_recovery_script(infra: InfraBackend, target: str, params: dict[str, Any]) -> dict[str, Any]:
    return await infra.apply("run_recovery_script", target, params)
