"""Runs allow-listed actions with timeouts, bounded retries and an audit trail.

An action counts as succeeded only when its function returned ok=True. Whether
the *service* recovered is decided separately by the verifier.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from backend.remediation.registry import get_action
from backend.schemas.agent_schema import ActionProposal, ExecutionResult
from backend.sources.base import InfraBackend
from backend.utils.helpers import utcnow
from backend.utils.logger import get_logger

logger = get_logger(__name__)

AuditFn = Callable[[dict[str, Any]], Awaitable[None]]


async def _noop_audit(_: dict[str, Any]) -> None:
    return None


async def execute_action(
    infra: InfraBackend,
    proposal: ActionProposal,
    *,
    approved_by: str | None = None,
    audit: AuditFn = _noop_audit,
    incident_id: str | None = None,
) -> ExecutionResult:
    spec = get_action(proposal.action_id)
    params = spec.validate_params(proposal.params)
    started = utcnow()
    base_audit = {"incident_id": incident_id, "action_id": spec.id, "target": proposal.target_service,
                  "params": params, "approved_by": approved_by, "tier": spec.tier.value}
    await audit({**base_audit, "outcome": "started"})

    attempts = 0
    last_detail = ""
    status = "failed"
    output: dict[str, Any] = {}
    for attempt in range(1, spec.max_retries + 2):
        attempts = attempt
        try:
            output = await asyncio.wait_for(spec.fn(infra, proposal.target_service, params),
                                            timeout=spec.timeout_seconds)
        except asyncio.TimeoutError:
            status, last_detail = "timed_out", f"no result within {spec.timeout_seconds:.0f}s"
        except Exception as exc:
            status, last_detail = "failed", f"{type(exc).__name__}: {exc}"
        else:
            if output.get("ok"):
                status, last_detail = "succeeded", str(output.get("detail", ""))
                break
            status, last_detail = "failed", str(output.get("detail", "action reported failure"))
        logger.warning("action %s attempt %d on %s: %s", spec.id, attempt, proposal.target_service, last_detail)
        if attempt <= spec.max_retries:
            await asyncio.sleep(min(0.5 * attempt, 2.0))

    result = ExecutionResult(
        proposal_id=proposal.proposal_id, action_id=spec.id, target_service=proposal.target_service,
        ok=status == "succeeded", status=status,  # type: ignore[arg-type]
        detail=last_detail, attempts=attempts, started_at=started, finished_at=utcnow(),
        output=output, approved_by=approved_by,
    )
    await audit({**base_audit, "outcome": status, "detail": last_detail, "attempts": attempts})
    return result
