"""Shared helpers for agent tests: run the investigation agents on a synthetic scenario."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from backend.agents.anomaly_detection_agent import AnomalyDetectionAgent, AnomalyInput
from backend.agents.base_agent import AgentContext
from backend.agents.log_analysis_agent import LogAnalysisAgent, LogAnalysisInput, default_window
from backend.agents.monitoring_agent import MonitoringAgent, MonitoringInput
from backend.agents.root_cause_agent import RootCauseAgent, RootCauseInput
from backend.events.event_bus import EventBus
from backend.llm.providers.mock import MockLLMProvider
from backend.models.enums import Severity
from backend.schemas.agent_schema import (
    AnomalyOutput,
    LogAnalysisOutput,
    MonitoringOutput,
    RootCauseOutput,
)
from backend.simulation.simulated_services import SimulatedEnvironment
from backend.sources.synthetic import synthetic_telemetry


@dataclass
class Investigation:
    env: SimulatedEnvironment
    ctx: AgentContext
    monitoring: MonitoringOutput
    anomalies: AnomalyOutput | None = None
    logs: LogAnalysisOutput | None = None
    rca: RootCauseOutput | None = None
    records: list[dict[str, Any]] = field(default_factory=list)


def make_context(env: SimulatedEnvironment) -> tuple[AgentContext, list[dict[str, Any]]]:
    records: list[dict[str, Any]] = []

    async def recorder(record: dict[str, Any]) -> None:
        records.append(record)

    ctx = AgentContext(telemetry=synthetic_telemetry(env), incident_id="test-incident", llm=MockLLMProvider(),
                       bus=EventBus(), recorder=recorder)
    return ctx, records


async def investigate(scenario: str | None, severity: Severity = Severity.P1, seed: int = 11) -> Investigation:
    env = SimulatedEnvironment(seed=seed)
    if scenario:
        env.inject(scenario, severity, run_id="test-run")
    ctx, records = make_context(env)
    monitoring = await MonitoringAgent().execute(ctx, MonitoringInput())
    inv = Investigation(env=env, ctx=ctx, monitoring=monitoring, records=records)
    alert = monitoring.alert
    if not alert.incident_detected:
        return inv
    services = alert.affected_services
    inv.anomalies = await AnomalyDetectionAgent().execute(ctx, AnomalyInput(services=services))
    start, end = default_window(alert.timestamp)
    inv.logs = await LogAnalysisAgent().execute(ctx, LogAnalysisInput(services=services, start=start, end=end))
    evidence = monitoring.evidence + inv.anomalies.evidence + inv.logs.evidence
    inv.rca = await RootCauseAgent().execute(ctx, RootCauseInput(alert=alert, evidence=evidence))
    return inv
