"""Read-only diagnostics requested by the Root Cause agent when evidence is thin.

They run automatically (read-only tier) and turn their results into Evidence so
the next scoring round can use them.
"""

from __future__ import annotations

from backend.models.enums import ActionTier, EvidenceKind
from backend.remediation.executor import AuditFn, _noop_audit, execute_action
from backend.remediation.registry import get_action
from backend.schemas.agent_schema import ActionProposal, DiagnosticResult, Evidence
from backend.sources.base import Telemetry


async def run_diagnostic(telemetry: Telemetry, action_id: str, service: str, *, incident_id: str | None = None,
                         audit: AuditFn = _noop_audit) -> DiagnosticResult:
    spec = get_action(action_id)
    if spec.tier != ActionTier.READ_ONLY:
        raise ValueError(f"{action_id} is not a read-only diagnostic")
    result = await execute_action(
        telemetry.infra,
        ActionProposal(action_id=action_id, tier=spec.tier, target_service=service, requires_approval=False),
        audit=audit, incident_id=incident_id,
    )
    data = result.output.get("data", {}) if result.ok else {}
    evidence: list[Evidence] = []
    ref = f"diagnostic:{action_id}:{service}"

    if action_id == "check_db_connectivity" and result.ok:
        detail = str(data.get("detail", ""))
        if not data.get("ok"):
            if "pool" in detail:
                evidence.append(Evidence(kind=EvidenceKind.DIAGNOSTIC, produced_by="diagnostics", service=service,
                                         source_ref=ref, content=f"DB check from {service}: {detail}",
                                         signals=["pool_saturated"], data=data, weight=1.3))
            else:
                evidence.append(Evidence(kind=EvidenceKind.DIAGNOSTIC, produced_by="diagnostics", service=service,
                                         source_ref=ref, content=f"DB check from {service} failed: {detail}",
                                         signals=["db_unreachable"], data=data, weight=1.3))
            if data.get("db_server_healthy"):
                evidence.append(Evidence(kind=EvidenceKind.DIAGNOSTIC, produced_by="diagnostics", service="shop-db",
                                         source_ref=ref, content="Database server itself reports healthy",
                                         signals=["db_healthy"], data=data, weight=1.0))
            else:
                evidence.append(Evidence(kind=EvidenceKind.DIAGNOSTIC, produced_by="diagnostics", service="shop-db",
                                         source_ref=ref, content="Database server is not healthy",
                                         signals=["db_down"], data=data, weight=1.2))
        else:
            evidence.append(Evidence(kind=EvidenceKind.DIAGNOSTIC, produced_by="diagnostics", service=service,
                                     source_ref=ref, content=f"DB check from {service} succeeded: {detail}",
                                     signals=["db_connectivity_ok"], data=data, weight=1.0))
    elif action_id == "health_check" and result.ok:
        healthy = bool(data.get("healthy"))
        evidence.append(Evidence(
            kind=EvidenceKind.DIAGNOSTIC, produced_by="diagnostics", service=service, source_ref=ref,
            content=f"Health check on {service}: {'healthy' if healthy else 'unhealthy'} "
                    f"(errors {data.get('error_rate_pct')}%, p95 {data.get('latency_p95_ms')} ms, "
                    f"version {data.get('version')})",
            signals=[] if healthy else ["unavailable"], data=data, weight=0.8,
        ))
    elif result.ok:
        evidence.append(Evidence(kind=EvidenceKind.DIAGNOSTIC, produced_by="diagnostics", service=service,
                                 source_ref=ref, content=f"{action_id} on {service}: {result.detail}",
                                 data=data, weight=0.5))

    return DiagnosticResult(action_id=action_id, service=service, ok=result.ok, detail=result.detail,
                            data=data, evidence=evidence)
