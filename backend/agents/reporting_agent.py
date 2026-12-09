"""Agent 6: Reporting.

Assembles the incident report from the recorded workflow state. Every factual
field (timeline, findings, actions, verification) is copied from agent outputs
and execution results; the LLM writes only the executive summary and the
preventive recommendations, with a deterministic fallback for both.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from backend.agents.base_agent import AgentContext, BaseAgent
from backend.llm.base import LLMRequest
from backend.models.enums import Severity
from backend.schemas.agent_schema import (
    AnomalyOutput,
    Evidence,
    ExecutionResult,
    IncidentAlert,
    IncidentReportData,
    LogAnalysisOutput,
    RagOutput,
    RemediationPlan,
    ReportNarrative,
    RootCauseOutput,
    TimelineEntry,
    VerificationResult,
)
from backend.services.cause_catalog import CAUSES


class ReportingInput(BaseModel):
    incident_id: str
    incident_code: str
    title: str
    severity: Severity
    status: str
    detected_at: datetime
    resolved_at: datetime | None = None
    alert: IncidentAlert
    anomalies: AnomalyOutput | None = None
    logs: LogAnalysisOutput | None = None
    knowledge: RagOutput | None = None
    root_cause: RootCauseOutput | None = None
    plan: RemediationPlan | None = None
    executions: list[ExecutionResult] = Field(default_factory=list)
    approvals: list[str] = Field(default_factory=list)  # "action on service approved by user"
    rejections: list[str] = Field(default_factory=list)
    verification: VerificationResult | None = None
    timeline: list[TimelineEntry] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)  # every evidence item gathered, for citations


class ReportingAgent(BaseAgent[ReportingInput, IncidentReportData]):
    name = "reporting"
    display_name = "Reporting Agent"
    responsibility = "Writes the incident report (JSON, HTML and PDF) from the recorded investigation."

    async def run(self, ctx: AgentContext, inp: ReportingInput) -> IncidentReportData:
        rca = inp.root_cause
        cause = CAUSES.get(rca.primary_cause_id) if rca else None
        resolution = (inp.resolved_at - inp.detected_at).total_seconds() if inp.resolved_at else None

        monitoring = [b.model_dump(mode="json") for b in inp.alert.breaches]
        monitoring_lines = [f"{b['service']} {b['metric']} = {b['value']:g} (threshold {b['threshold']:g}, "
                            f"{b['severity']})" for b in monitoring] or [inp.alert.description]
        anomaly_lines = [f"{a.service} {a.metric}: {a.detail}" for a in (inp.anomalies.anomalies if inp.anomalies else [])][:8]
        log_lines = [f"{c.count}x {c.level} [{c.category}] {c.sample_message[:180]}"
                     for c in (inp.logs.error_patterns if inp.logs else [])][:8]
        hist_lines = [f"{h.source} ({h.source_type}, similarity {h.similarity:.2f})"
                      + (f": past cause {h.root_cause}" if h.root_cause else "")
                      for h in (inp.knowledge.hits if inp.knowledge else [])][:6]
        recommended = [f"{p.action_id}({p.target_service}) - {'approval required' if p.requires_approval else 'automatic'}"
                       for p in (inp.plan.proposals if inp.plan else [])]
        executed = [f"{e.action_id}({e.target_service}): {e.status} - {e.detail}"
                    + (f" (approved by {e.approved_by})" if e.approved_by else "") for e in inp.executions]
        verification = inp.verification.detail if inp.verification else "Recovery was not verified."
        index = {e.key: e.content for e in inp.evidence}
        for out in (inp.anomalies, inp.logs, inp.knowledge):
            if out is not None:
                index.update({e.key: e.content for e in out.evidence})
        supporting = [index.get(k, k) for k in (rca.supporting_evidence if rca else [])][:8]

        fallback = ReportNarrative(
            executive_summary=self._template_summary(inp, resolution),
            preventive_recommendations=list(cause.preventive) if cause else [],
        )
        response = await ctx.llm.generate(LLMRequest(
            agent_name=self.name, task="report_narrative", incident_id=ctx.incident_id,
            system="You write incident report summaries for engineering leadership. Use only the facts given. "
                   "Do not overstate certainty.",
            prompt=(f"Incident {inp.incident_code}: {inp.title} ({inp.severity.value}).\n"
                    f"Root cause: {rca.primary_cause if rca else 'undetermined'} "
                    f"(confidence {rca.confidence if rca else 0:.2f}).\n"
                    f"Actions: {'; '.join(executed) or 'none'}.\nVerification: {verification}\n"
                    f"Investigation: {rca.investigation_summary if rca else ''}\n"
                    "Write a 3-4 sentence executive summary and 2-4 preventive recommendations."),
            response_schema=ReportNarrative, fallback=fallback, max_output_tokens=600,
        ))
        narrative = response.parsed or fallback

        return IncidentReportData(
            incident_id=inp.incident_id, incident_code=inp.incident_code, title=inp.title, severity=inp.severity,
            status=inp.status, affected_services=inp.alert.affected_services or [inp.alert.service or "unknown"],
            detected_at=inp.detected_at, resolved_at=inp.resolved_at, resolution_seconds=resolution,
            timeline=sorted(inp.timeline, key=lambda t: t.ts),
            monitoring_findings=monitoring_lines, anomaly_findings=anomaly_lines, log_findings=log_lines,
            historical_findings=hist_lines,
            root_cause=rca.primary_cause if rca else "Undetermined",
            confidence=rca.confidence if rca else 0.0, supporting_evidence=supporting,
            actions_recommended=recommended, actions_approved=inp.approvals + [f"REJECTED: {r}" for r in inp.rejections],
            actions_executed=executed, recovery_verification=verification,
            executive_summary=narrative.executive_summary,
            preventive_recommendations=narrative.preventive_recommendations or (list(cause.preventive) if cause else []),
        )

    @staticmethod
    def _template_summary(inp: ReportingInput, resolution: float | None) -> str:
        rca = inp.root_cause
        text = f"{inp.title} ({inp.severity.value}) affected {', '.join(inp.alert.affected_services or [inp.alert.service or 'a service'])}."
        if rca:
            text += f" The investigation attributed it to {rca.primary_cause.lower()} on {rca.target_service} " \
                    f"(confidence {rca.confidence:.2f})."
        ok = [e for e in inp.executions if e.ok]
        if ok:
            text += " Recovery action(s): " + ", ".join(f"{e.action_id} on {e.target_service}" for e in ok) + "."
        if inp.verification and inp.verification.recovered and resolution is not None:
            text += f" Recovery was verified; total resolution time {resolution / 60:.1f} minutes."
        elif inp.status == "escalated":
            text += " The incident was escalated to an engineer."
        return text

    def summarize(self, out: IncidentReportData) -> tuple[str, float | None, list[str]]:
        return f"Report generated for {out.incident_code}", out.confidence, []
