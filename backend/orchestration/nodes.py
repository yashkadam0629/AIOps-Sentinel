"""LangGraph node implementations for the incident workflow.

Each node: (1) rebuilds typed inputs from the JSON state, (2) runs one agent or
step, (3) persists its results, (4) returns a partial state update. Failures are
caught by `guarded`: a failing investigation step is recorded and the workflow
escalates to an engineer instead of crashing. LangGraph's interrupt signals are
always re-raised.
"""

from __future__ import annotations

import functools
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphBubbleUp
from langgraph.types import interrupt

from backend.agents.anomaly_detection_agent import AnomalyDetectionAgent, AnomalyInput
from backend.agents.log_analysis_agent import LogAnalysisAgent, LogAnalysisInput, default_window
from backend.agents.monitoring_agent import MonitoringAgent, MonitoringInput
from backend.agents.rag_knowledge_agent import RagInput, RagKnowledgeAgent
from backend.agents.remediation_agent import RemediationAgent, RemediationInput, tried_key
from backend.agents.reporting_agent import ReportingAgent, ReportingInput
from backend.agents.root_cause_agent import RootCauseAgent, RootCauseInput
from backend.config import DATA_DIR
from backend.events.event_bus import AgentEvent, get_event_bus
from backend.models.enums import EvidenceKind, IncidentStatus, Severity
from backend.orchestration.graph_state import IncidentState
from backend.orchestration.runtime import Runtime, runtime_from
from backend.remediation.diagnostics import run_diagnostic
from backend.remediation.verifier import verify_recovery
from backend.schemas.agent_schema import (
    ActionProposal,
    AnomalyOutput,
    Evidence,
    ExecutionResult,
    IncidentAlert,
    KnowledgeHit,
    LogAnalysisOutput,
    RagOutput,
    RemediationPlan,
    RootCauseOutput,
    TimelineEntry,
    VerificationResult,
)
from backend.security import action_policy
from backend.services import incident_service as svc
from backend.services.notification_service import notify
from backend.services.prioritization import priority_score
from backend.services.report_service import render_html, render_pdf
from backend.utils.helpers import utcnow
from backend.utils.logger import get_logger

logger = get_logger(__name__)

MAX_DIAGNOSTIC_ROUNDS = 2
MAX_REINVESTIGATIONS = 1
REPORTS_DIR = DATA_DIR / "reports"

NodeFn = Callable[[IncidentState, RunnableConfig], Awaitable[dict[str, Any]]]


def guarded(name: str, *, fatal: bool = True) -> Callable[[NodeFn], NodeFn]:
    """Record node failures in state; fatal failures route the incident to escalation."""

    def decorator(fn: NodeFn) -> NodeFn:
        @functools.wraps(fn)
        async def wrapper(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
            try:
                return await fn(state, config)
            except GraphBubbleUp:
                raise  # interrupts and other control-flow signals belong to LangGraph
            except Exception as exc:
                logger.exception("node %s failed", name)
                update: dict[str, Any] = {"errors": [{"node": name, "error": f"{type(exc).__name__}: {exc}"[:500],
                                                      "ts": utcnow().isoformat()}]}
                if fatal:
                    update["fatal_error"] = f"{name} failed: {type(exc).__name__}"
                await get_event_bus().publish(AgentEvent(
                    incident_id=state.get("incident_id"), event_type="node_failed", agent=name, status="failed",
                    summary=f"{name} failed: {exc}"[:300]))
                return update

        return wrapper

    return decorator


# ------------------------------------------------------------------ helpers
def _alert(state: IncidentState) -> IncidentAlert:
    return IncidentAlert.model_validate(state["alert"])


def _evidence(state: IncidentState) -> list[Evidence]:
    return [Evidence.model_validate(e) for e in state.get("evidence", [])]


def _dump(items: list[Any]) -> list[dict[str, Any]]:
    return [i.model_dump(mode="json") for i in items]


async def _save_evidence(rt: Runtime, state: IncidentState, items: list[Evidence]) -> None:
    if rt.persist and state.get("incident_id") and items:
        await svc.save_evidence(state["incident_id"], items)


async def _status(rt: Runtime, state: IncidentState, status: IncidentStatus, **fields: Any) -> None:
    if rt.persist and state.get("incident_id"):
        await svc.set_status(state["incident_id"], status, **fields)
    await (rt.bus or get_event_bus()).publish(AgentEvent(
        incident_id=state.get("incident_id"), event_type="status_changed", status=status.value,
        summary=f"Status: {status.value.replace('_', ' ')}"))


# ------------------------------------------------------------------ nodes
@guarded("monitoring")
async def monitor_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    rt = runtime_from(config)
    if state.get("alert") and state["alert"].get("incident_detected"):
        return {}  # alert supplied by the caller (incident replay)
    ctx = rt.context(state["mode"], None, state.get("thread_id"))
    out = await MonitoringAgent().execute(ctx, MonitoringInput())
    update: dict[str, Any] = {"alert": out.alert.model_dump(mode="json"), "evidence": _dump(out.evidence)}
    if not out.alert.incident_detected:
        update["status"] = "no_incident"
    return update


@guarded("create_incident")
async def create_incident_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    rt = runtime_from(config)
    alert = _alert(state)
    thread_id = state["thread_id"]
    bus = rt.bus or get_event_bus()
    if rt.persist:
        duplicate = await svc.find_open_duplicate(alert.correlation_key, alert.affected_services)
        if duplicate is not None and duplicate.graph_thread_id != thread_id:
            await svc.attach_alert_to(str(duplicate.id), alert)
            await bus.publish(AgentEvent(incident_id=str(duplicate.id), event_type="correlated_alert",
                                         agent="monitoring",
                                         summary=f"New alert correlated with this incident: {alert.description}"))
            return {"duplicate_of": str(duplicate.id), "status": "correlated"}

    incident_id = thread_id
    score = priority_score(alert.severity or Severity.P3, alert.affected_services, alert.timestamp, rt.topology)
    if rt.persist:
        incident = await svc.create_incident(incident_id, thread_id, alert, state["mode"], score)
        code = incident.code
        await svc.link_simulation(state.get("simulation_run_id"), incident_id)
        await svc.save_evidence(incident_id, _evidence(state))
    else:
        code = f"INC-TEST-{thread_id[:6]}"
    await bus.publish(AgentEvent(incident_id=incident_id, event_type="incident_created", agent="monitoring",
                                 status="investigating",
                                 summary=f"{code} created ({alert.severity}): {alert.description}",
                                 data={"priority": score, "incident_code": code}))
    if alert.severity == Severity.P1:
        await notify("critical_incident", f"{code} {alert.severity}: {alert.incident_type} on {alert.service}",
                     alert.description, incident_id=incident_id)
    return {"incident_id": incident_id, "incident_code": code, "status": IncidentStatus.INVESTIGATING.value}


@guarded("anomaly_detection", fatal=False)
async def anomaly_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    rt = runtime_from(config)
    alert = _alert(state)
    ctx = rt.context(state["mode"], state["incident_id"], state.get("thread_id"))
    out = await AnomalyDetectionAgent().execute(ctx, AnomalyInput(services=alert.affected_services or [alert.service]))
    await _save_evidence(rt, state, out.evidence)
    return {"anomalies": out.model_dump(mode="json"), "evidence": _dump(out.evidence)}


@guarded("log_analysis", fatal=False)
async def log_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    rt = runtime_from(config)
    alert = _alert(state)
    ctx = rt.context(state["mode"], state["incident_id"], state.get("thread_id"))
    start, end = default_window(alert.timestamp)
    services = sorted(set(alert.affected_services) | set(rt.topology.dependencies_of(alert.service or "")))
    out = await LogAnalysisAgent().execute(ctx, LogAnalysisInput(services=services, start=start, end=end))
    await _save_evidence(rt, state, out.evidence)
    return {"logs": out.model_dump(mode="json"), "evidence": _dump(out.evidence)}


@guarded("rag_knowledge", fatal=False)
async def rag_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    rt = runtime_from(config)
    ctx = rt.context(state["mode"], state["incident_id"], state.get("thread_id"))
    logs = LogAnalysisOutput.model_validate(state["logs"]) if state.get("logs") else None
    out = await RagKnowledgeAgent(rt.store()).execute(ctx, RagInput(
        alert=_alert(state), log_patterns=logs.error_patterns if logs else [],
        exclude_incident_code=state.get("incident_code")))
    await _save_evidence(rt, state, out.evidence)
    return {"knowledge": out.model_dump(mode="json"), "evidence": _dump(out.evidence)}


@guarded("root_cause")
async def root_cause_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    rt = runtime_from(config)
    ctx = rt.context(state["mode"], state["incident_id"], state.get("thread_id"))
    round_number = state.get("counters", {}).get("rca_rounds", 0) + 1
    knowledge = RagOutput.model_validate(state["knowledge"]).hits if state.get("knowledge") else []
    rca = await RootCauseAgent().execute(ctx, RootCauseInput(
        alert=_alert(state), evidence=_evidence(state), knowledge=knowledge,
        excluded_causes=state.get("excluded_causes", []), round=round_number))
    if rt.persist:
        await svc.save_rca(state["incident_id"], rca, round_number)
    await _save_evidence(rt, state, rca.new_evidence)
    return {"rca": rca.model_dump(mode="json"), "evidence": _dump(rca.new_evidence),
            "counters": {**state.get("counters", {}), "rca_rounds": round_number}}


@guarded("diagnostics")
async def diagnostics_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    rt = runtime_from(config)
    await _status(rt, state, IncidentStatus.AWAITING_DIAGNOSTICS)
    rca = RootCauseOutput.model_validate(state["rca"])
    alert = _alert(state)
    telemetry = rt.telemetry(state["mode"], state.get("thread_id"))
    targets = list(dict.fromkeys(t for t in (rca.target_service, alert.service) if t))
    results, evidence = [], []
    for action_id in rca.diagnostic_requests:
        for target in targets:
            result = await run_diagnostic(telemetry, action_id, target, incident_id=state["incident_id"],
                                          audit=_audit(rt))
            results.append(result)
            evidence.extend(result.evidence)
    await _save_evidence(rt, state, evidence)
    rounds = state.get("counters", {}).get("diagnostic_rounds", 0) + 1
    await (rt.bus or get_event_bus()).publish(AgentEvent(
        incident_id=state["incident_id"], event_type="diagnostics_completed", agent="diagnostics",
        summary=f"Ran {len(results)} read-only diagnostic(s): " + "; ".join(r.detail for r in results)[:250],
        evidence_keys=[e.key for e in evidence]))
    await _status(rt, state, IncidentStatus.INVESTIGATING)
    return {"diagnostics": _dump(results), "evidence": _dump(evidence),
            "counters": {**state.get("counters", {}), "diagnostic_rounds": rounds}}


@guarded("remediation")
async def plan_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    rt = runtime_from(config)
    max_actions = int(action_policy.load_policy().get("execution", {}).get("max_actions_per_incident", 3))
    if len(state.get("executions", [])) >= max_actions:
        return {"pending_proposal": None, "escalation_reason": f"Reached the limit of {max_actions} actions"}
    ctx = rt.context(state["mode"], state["incident_id"], state.get("thread_id"))
    rca = RootCauseOutput.model_validate(state["rca"])
    severity = _alert(state).severity or Severity.P3
    plan = await RemediationAgent().execute(ctx, RemediationInput(root_cause=rca, severity=severity,
                                                                 tried=state.get("tried", [])))
    if not plan.proposals:
        return {"plan": plan.model_dump(mode="json"), "pending_proposal": None,
                "escalation_reason": "No untried remediation is available for the diagnosed cause"}
    proposal = plan.proposals[0]
    if rt.persist:
        await svc.save_proposal(state["incident_id"], proposal)
    return {"plan": plan.model_dump(mode="json"), "pending_proposal": proposal.model_dump(mode="json")}


@guarded("human_approval")
async def approval_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    rt = runtime_from(config)
    proposal = ActionProposal.model_validate(state["pending_proposal"])
    alert = _alert(state)
    decision = action_policy.evaluate(proposal.action_id, proposal.target_service, proposal.params,
                                      alert.severity or Severity.P3, rt.topology.tier(proposal.target_service))
    role = (decision.required_role.value if decision.required_role else "approver")
    approval_id = None
    if rt.persist:
        request, created = await svc.create_approval_request(state["incident_id"], proposal, state["thread_id"], role)
        approval_id = str(request.id)
        if created:
            await svc.set_status(state["incident_id"], IncidentStatus.AWAITING_APPROVAL)
            await (rt.bus or get_event_bus()).publish(AgentEvent(
                incident_id=state["incident_id"], event_type="approval_requested", agent="remediation",
                status="waiting_approval",
                summary=f"Approval needed: {proposal.action_id} on {proposal.target_service} ({role})",
                data={"approval_id": approval_id, "action_id": proposal.action_id}))
            await notify("approval_requested",
                         f"{state.get('incident_code')}: approve {proposal.action_id} on {proposal.target_service}?",
                         proposal.rationale, incident_id=state["incident_id"])

    value = interrupt({"approval_id": approval_id, "proposal": proposal.model_dump(mode="json"),
                       "required_role": role})

    decided = str(value.get("decision", "rejected"))
    record = {"proposal_id": proposal.proposal_id, "action_id": proposal.action_id,
              "target": proposal.target_service, "decision": decided, "user": value.get("user"),
              "comment": value.get("comment"), "ts": utcnow().isoformat()}
    if decided == "approved":
        return {"decisions": [record]}  # execute_node moves the incident to `remediating`
    if rt.persist:
        await svc.mark_action_rejected(state["incident_id"], proposal.proposal_id)
    return {"decisions": [record], "pending_proposal": None,
            "escalation_reason": f"{proposal.action_id} on {proposal.target_service} was rejected by "
                                 f"{value.get('user') or 'an engineer'}"}


@guarded("execute")
async def execute_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    rt = runtime_from(config)
    proposal = ActionProposal.model_validate(state["pending_proposal"])
    approved_by = None
    if proposal.requires_approval:
        approvals = [d for d in state.get("decisions", []) if d["proposal_id"] == proposal.proposal_id
                     and d["decision"] == "approved"]
        if not approvals:
            raise PermissionError("refusing to run an action that requires approval without one")
        approved_by = approvals[-1].get("user") or "approver"
    await _status(rt, state, IncidentStatus.REMEDIATING)
    telemetry = rt.telemetry(state["mode"], state.get("thread_id"))
    result = await RemediationAgent.run_action(telemetry.infra, proposal, approved_by=approved_by,
                                               audit=_audit(rt), incident_id=state["incident_id"])
    if rt.persist:
        await svc.record_execution(state["incident_id"], proposal, result)
    await (rt.bus or get_event_bus()).publish(AgentEvent(
        incident_id=state["incident_id"], event_type="action_executed", agent="remediation",
        status=result.status, summary=f"{proposal.action_id} on {proposal.target_service}: {result.status} - "
                                      f"{result.detail}"[:300]))
    return {"executions": [result.model_dump(mode="json")],
            "tried": [tried_key(proposal.action_id, proposal.target_service)]}


@guarded("verify")
async def verify_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    rt = runtime_from(config)
    await _status(rt, state, IncidentStatus.VERIFYING)
    proposal = ActionProposal.model_validate(state["pending_proposal"])
    last = ExecutionResult.model_validate(state["executions"][-1])
    telemetry = rt.telemetry(state["mode"], state.get("thread_id"))
    if last.ok:
        verification = await verify_recovery(telemetry, _alert(state), rt.verify_settle_seconds,
                                             proposal.target_service)
    else:
        verification = VerificationResult(recovered=False, detail=f"Action did not complete: {last.detail}")
    if rt.persist:
        await svc.mark_action_verified(state["incident_id"], proposal.proposal_id, verification.recovered)
    await (rt.bus or get_event_bus()).publish(AgentEvent(
        incident_id=state["incident_id"], event_type="verification", agent="remediation",
        status="recovered" if verification.recovered else "not_recovered", summary=verification.detail[:300]))

    update: dict[str, Any] = {"verification": verification.model_dump(mode="json")}
    if verification.recovered:
        update["route_hint"] = "report"
        update["status"] = IncidentStatus.RESOLVED.value
        await notify("recovered", f"{state.get('incident_code')} recovered",
                     f"{proposal.action_id} on {proposal.target_service} restored the service.",
                     incident_id=state["incident_id"])
        return update

    await notify("remediation_failed", f"{state.get('incident_code')}: remediation did not restore the service",
                 verification.detail, incident_id=state["incident_id"])
    plan = RemediationPlan.model_validate(state["plan"])
    tried = set(state.get("tried", [])) | {tried_key(proposal.action_id, proposal.target_service)}
    remaining = [p for p in plan.proposals if tried_key(p.action_id, p.target_service) not in tried]
    counters = state.get("counters", {})
    if remaining:
        update["route_hint"] = "plan"
    elif counters.get("reinvestigations", 0) < MAX_REINVESTIGATIONS:
        rca = RootCauseOutput.model_validate(state["rca"])
        update["route_hint"] = "reinvestigate"
        update["excluded_causes"] = [rca.primary_cause_id]
        update["counters"] = {**counters, "reinvestigations": counters.get("reinvestigations", 0) + 1}
        failed = Evidence(kind=EvidenceKind.DIAGNOSTIC, produced_by="verification", service=proposal.target_service,
                          source_ref=f"verification:{proposal.proposal_id}",
                          content=f"{proposal.action_id} on {proposal.target_service} did not restore the service: "
                                  f"{verification.detail}"[:500], signals=[], weight=0.5)
        update["evidence"] = [failed.model_dump(mode="json")]
        await _save_evidence(rt, state, [failed])
    else:
        update["route_hint"] = "escalate"
        update["escalation_reason"] = "The service did not recover after remediation and re-investigation"
    return update


@guarded("escalate", fatal=False)
async def escalate_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    rt = runtime_from(config)
    reason = state.get("escalation_reason") or state.get("fatal_error") or "Insufficient evidence to act safely"
    await _status(rt, state, IncidentStatus.ESCALATED)
    await (rt.bus or get_event_bus()).publish(AgentEvent(
        incident_id=state.get("incident_id"), event_type="escalated", status="escalated",
        summary=f"Escalated to an engineer: {reason}"[:300]))
    await notify("escalated", f"{state.get('incident_code')} needs an engineer", reason,
                 incident_id=state.get("incident_id"))
    return {"status": IncidentStatus.ESCALATED.value, "escalation_reason": reason}


@guarded("reporting", fatal=False)
async def report_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    rt = runtime_from(config)
    ctx = rt.context(state["mode"], state["incident_id"], state.get("thread_id"))
    alert = _alert(state)
    resolved = state.get("status") == IncidentStatus.RESOLVED.value
    resolved_at = rt.telemetry(state["mode"], state.get("thread_id")).metrics.now() if resolved else None
    timeline: list[TimelineEntry] = []
    if rt.persist:
        timeline = [TimelineEntry(ts=ts, agent=agent, event=etype.replace("_", " "), detail=summary)
                    for ts, agent, etype, summary in await svc.timeline_for(state["incident_id"])]
    else:
        timeline = [TimelineEntry(ts=e.ts, agent=e.agent, event=e.event_type, detail=e.summary)
                    for e in (rt.bus or get_event_bus()).history if e.incident_id == state["incident_id"]]
    decisions = state.get("decisions", [])
    report = await ReportingAgent().execute(ctx, ReportingInput(
        incident_id=state["incident_id"], incident_code=state.get("incident_code") or "INC",
        title=_title_for(state), severity=alert.severity or Severity.P3,
        status="resolved" if resolved else "escalated", detected_at=alert.timestamp, resolved_at=resolved_at,
        alert=alert,
        anomalies=AnomalyOutput.model_validate(state["anomalies"]) if state.get("anomalies") else None,
        logs=LogAnalysisOutput.model_validate(state["logs"]) if state.get("logs") else None,
        knowledge=RagOutput.model_validate(state["knowledge"]) if state.get("knowledge") else None,
        root_cause=RootCauseOutput.model_validate(state["rca"]) if state.get("rca") else None,
        plan=RemediationPlan.model_validate(state["plan"]) if state.get("plan") else None,
        executions=[ExecutionResult.model_validate(e) for e in state.get("executions", [])],
        approvals=[f"{d['action_id']} on {d['target']} approved by {d.get('user')}" for d in decisions
                   if d["decision"] == "approved"],
        rejections=[f"{d['action_id']} on {d['target']} rejected by {d.get('user')}" for d in decisions
                    if d["decision"] != "approved"],
        verification=VerificationResult.model_validate(state["verification"]) if state.get("verification") else None,
        timeline=timeline, evidence=_evidence(state),
    ))
    report_id = None
    if rt.persist:
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        pdf_path = REPORTS_DIR / f"{report.incident_code}.pdf"
        pdf_path.write_bytes(render_pdf(report))
        report_id = await svc.save_report(state["incident_id"], report, render_html(report), pdf_path.name)
        if resolved:
            await svc.set_status(state["incident_id"], IncidentStatus.RESOLVED, resolved_at=resolved_at)
    return {"report_id": report_id, "status": "resolved" if resolved else "escalated"}


@guarded("store_memory", fatal=False)
async def memory_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    rt = runtime_from(config)
    rca = RootCauseOutput.model_validate(state["rca"]) if state.get("rca") else None
    logs = LogAnalysisOutput.model_validate(state["logs"]) if state.get("logs") else None
    if rt.persist and state.get("report_id"):
        from backend.database import get_session_factory
        from backend.models import IncidentReport
        from backend.schemas.agent_schema import IncidentReportData

        async with get_session_factory()() as session:
            row = await session.get(IncidentReport, uuid.UUID(state["report_id"]))
            report = IncidentReportData.model_validate(row.report) if row else None
        if report is not None:
            await svc.remember_incident(rt.store(), report, rca,
                                        [c.template for c in (logs.error_patterns if logs else [])
                                         if c.level in {"ERROR", "CRITICAL"}] or
                                        [c.template for c in (logs.error_patterns if logs else [])][:5],
                                        state.get("status", "resolved"))
        await svc.score_simulation(state.get("simulation_run_id"), rca)
    await (rt.bus or get_event_bus()).publish(AgentEvent(
        incident_id=state.get("incident_id"), event_type="workflow_completed", status=state.get("status"),
        summary=f"Workflow finished: {state.get('status')}; incident stored in memory"))
    return {}


def _title_for(state: IncidentState) -> str:
    alert = _alert(state)
    return f"{(alert.incident_type or 'Incident').replace('_', ' ').title()} on {alert.service}"


def _audit(rt: Runtime) -> Callable[[dict[str, Any]], Awaitable[None]]:
    async def audit(entry: dict[str, Any]) -> None:
        if rt.persist:
            await svc.write_audit(entry)

    return audit


# ------------------------------------------------------------------ routing
def route_after_monitor(state: IncidentState) -> str:
    alert = state.get("alert") or {}
    return "create_incident" if alert.get("incident_detected") and not state.get("fatal_error") else "end"


def route_after_create(state: IncidentState) -> str:
    if state.get("duplicate_of") or state.get("fatal_error") or not state.get("incident_id"):
        return "end"
    return "anomaly_detection"


def route_after_rca(state: IncidentState) -> str:
    if state.get("fatal_error") or not state.get("rca"):
        return "escalate"
    rca = state["rca"]
    if rca.get("sufficient_evidence"):
        return "plan_remediation"
    if state.get("counters", {}).get("diagnostic_rounds", 0) < MAX_DIAGNOSTIC_ROUNDS and rca.get("diagnostic_requests"):
        return "diagnostics"
    return "escalate"


def route_after_plan(state: IncidentState) -> str:
    proposal = state.get("pending_proposal")
    if state.get("fatal_error") or not proposal:
        return "escalate"
    return "human_approval" if proposal.get("requires_approval") else "execute"


def route_after_approval(state: IncidentState) -> str:
    if state.get("fatal_error"):
        return "escalate"
    decisions = state.get("decisions", [])
    return "execute" if decisions and decisions[-1]["decision"] == "approved" and state.get("pending_proposal") \
        else "escalate"


def route_after_verify(state: IncidentState) -> str:
    if state.get("fatal_error"):
        return "escalate"
    return {"report": "report", "plan": "plan_remediation", "reinvestigate": "root_cause"}.get(
        state.get("route_hint") or "", "escalate")


def knowledge_hits(state: IncidentState) -> list[KnowledgeHit]:
    return RagOutput.model_validate(state["knowledge"]).hits if state.get("knowledge") else []
