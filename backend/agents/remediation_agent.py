"""Agent 5: Remediation.

Planning: maps the diagnosed cause to allow-listed actions, skips actions already
tried, validates parameters and asks the policy engine whether each action may
run automatically or needs human approval.

Execution (`execute()`): runs one approved/permitted proposal through the
executor. The agent never reports success on its own; the executor's result and
the verifier decide.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from backend.agents.base_agent import AgentContext, BaseAgent
from backend.llm.base import LLMRequest
from backend.models.enums import Severity
from backend.remediation.executor import AuditFn, _noop_audit, execute_action
from backend.remediation.registry import get_action
from backend.schemas.agent_schema import ActionProposal, ExecutionResult, RemediationPlan, RootCauseOutput
from backend.security import action_policy
from backend.services.cause_catalog import CAUSES
from backend.sources.base import InfraBackend
from backend.utils.exceptions import PolicyViolationError


class RemediationInput(BaseModel):
    root_cause: RootCauseOutput
    severity: Severity
    tried: list[str] = Field(default_factory=list)  # "action_id:target" already executed


class ApprovalRationale(BaseModel):
    rationale: str
    expected_outcome: str


class RemediationAgent(BaseAgent[RemediationInput, RemediationPlan]):
    name = "remediation"
    display_name = "Remediation Agent"
    responsibility = "Proposes allow-listed recovery actions, applies the safety policy and executes approved ones."
    max_retries = 0

    async def run(self, ctx: AgentContext, inp: RemediationInput) -> RemediationPlan:
        rca = inp.root_cause
        cause = CAUSES.get(rca.primary_cause_id)
        if cause is None:
            return RemediationPlan(cause_id=rca.primary_cause_id, summary="No remediation defined for this cause.")
        target = rca.target_service or "unknown"
        proposals: list[ActionProposal] = []
        for action_id, target_hint, params in cause.remediations:
            service = target if target_hint == "target" else target_hint
            if f"{action_id}:{service}" in inp.tried:
                continue
            spec = get_action(action_id)
            params = dict(params)
            if action_id == "scale_service":
                low, high = action_policy.scale_bounds(service)
                params["replicas"] = max(low, min(high, int(params.get("replicas", low + 1))))
            try:
                decision = action_policy.evaluate(action_id, service, params, inp.severity,
                                                  ctx.topology.tier(service))
            except PolicyViolationError as exc:
                self.logger.warning("policy rejected %s on %s: %s", action_id, service, exc.message)
                continue
            proposals.append(ActionProposal(
                action_id=action_id, tier=spec.tier, target_service=service, params=params,
                risks=list(spec.risks), expected_outcome=spec.expected_outcome,
                requires_approval=decision.requires_approval, policy_reason=decision.reason,
                evidence_keys=rca.supporting_evidence[:6],
                rationale=f"{rca.primary_cause} diagnosed on {service} with confidence {rca.confidence:.2f}. "
                          f"{spec.description}.",
            ))

        if proposals:
            first = proposals[0]
            fallback = ApprovalRationale(rationale=first.rationale, expected_outcome=first.expected_outcome)
            response = await ctx.llm.generate(LLMRequest(
                agent_name=self.name, task="approval_rationale", incident_id=ctx.incident_id,
                system="You write short, factual justifications for an on-call engineer approving a recovery "
                       "action. Do not propose other actions or commands.",
                prompt=(f"Diagnosis: {rca.primary_cause} (confidence {rca.confidence:.2f}) on "
                        f"{first.target_service}.\nSummary: {rca.investigation_summary}\n"
                        f"Proposed action: {first.action_id} {first.params} - {get_action(first.action_id).description}"
                        f"\nWrite a 2-sentence rationale and a 1-sentence expected outcome."),
                response_schema=ApprovalRationale, fallback=fallback, max_output_tokens=300,
            ))
            if response.parsed is not None:
                first.rationale = response.parsed.rationale[:800]
                first.expected_outcome = response.parsed.expected_outcome[:400]

        summary = (f"{len(proposals)} action(s) proposed for {rca.primary_cause}: "
                   + ", ".join(f"{p.action_id}({p.target_service})"
                               f"{' [approval]' if p.requires_approval else ' [auto]'}" for p in proposals)
                   if proposals else "No untried remediation remains for this cause.")
        return RemediationPlan(cause_id=rca.primary_cause_id, proposals=proposals, summary=summary)

    def summarize(self, out: RemediationPlan) -> tuple[str, float | None, list[str]]:
        return out.summary, None, []

    @staticmethod
    async def run_action(infra: InfraBackend, proposal: ActionProposal, *, approved_by: str | None,
                         audit: AuditFn = _noop_audit, incident_id: str | None = None) -> ExecutionResult:
        """Execute one proposal. Callers must have obtained approval when `requires_approval` is set."""
        if proposal.requires_approval and not approved_by:
            raise PolicyViolationError(f"{proposal.action_id} requires approval before execution")
        return await execute_action(infra, proposal, approved_by=approved_by, audit=audit, incident_id=incident_id)


def tried_key(action_id: str, target: str) -> str:
    return f"{action_id}:{target}"


def proposal_from_dict(data: dict[str, Any]) -> ActionProposal:
    return ActionProposal.model_validate(data)
