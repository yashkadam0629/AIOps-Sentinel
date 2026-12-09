"""Agent Control Center endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from sqlalchemy import func, select

from backend.agents.anomaly_detection_agent import AnomalyDetectionAgent
from backend.agents.base_agent import agent_stats
from backend.agents.log_analysis_agent import LogAnalysisAgent
from backend.agents.monitoring_agent import MonitoringAgent
from backend.agents.predictive_analysis_agent import PredictiveAnalysisAgent
from backend.agents.rag_knowledge_agent import RagKnowledgeAgent
from backend.agents.remediation_agent import RemediationAgent
from backend.agents.reporting_agent import ReportingAgent
from backend.agents.root_cause_agent import RootCauseAgent
from backend.dependencies import SessionDep
from backend.models import AgentExecution, ApprovalRequest
from backend.models.enums import ApprovalStatus, ExecutionStatus
from backend.orchestration.incident_graph import mermaid
from backend.security.permissions import Viewer

router = APIRouter(tags=["agents"])

AGENTS = [MonitoringAgent, AnomalyDetectionAgent, LogAnalysisAgent, RagKnowledgeAgent, RootCauseAgent,
          RemediationAgent, ReportingAgent, PredictiveAnalysisAgent]


@router.get("/api/agents/status")
async def status(session: SessionDep, _: Viewer) -> list[dict[str, Any]]:
    totals = {row[0]: row[1:] for row in (await session.execute(
        select(AgentExecution.agent_name, func.count(), func.avg(AgentExecution.duration_ms),
               func.max(AgentExecution.started_at),
               func.count().filter(AgentExecution.status == ExecutionStatus.COMPLETED))
        .group_by(AgentExecution.agent_name))).all()}
    waiting = await session.scalar(select(func.count()).select_from(ApprovalRequest).where(
        ApprovalRequest.status == ApprovalStatus.PENDING)) or 0
    out = []
    for cls in AGENTS:
        name = cls.name
        count, avg_ms, last, ok = totals.get(name, (0, None, None, 0))
        recent = (await session.scalars(select(AgentExecution).where(AgentExecution.agent_name == name)
                                        .order_by(AgentExecution.started_at.desc()).limit(8))).all()
        live = agent_stats(name)
        state = live.status if live.executions else "idle"
        if name == "remediation" and waiting:
            state = "waiting_for_approval"
        out.append({
            "name": name, "display_name": cls.display_name, "responsibility": cls.responsibility,
            "status": state, "pending_approvals": waiting if name == "remediation" else 0,
            "last_execution": last.isoformat() if last else None, "executions": int(count or 0),
            "success_rate": round(float(ok or 0) / count, 3) if count else None,
            "avg_duration_ms": round(float(avg_ms), 1) if avg_ms is not None else None,
            "recent": [{"ts": r.started_at.isoformat(), "status": r.status.value, "duration_ms": r.duration_ms,
                        "incident_id": str(r.incident_id) if r.incident_id else None, "summary": r.summary}
                       for r in recent],
        })
    return out


@router.get("/api/graph/mermaid")
async def graph(_: Viewer) -> dict[str, str]:
    return {"mermaid": mermaid()}
