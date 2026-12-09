"""Unit tests for the individual agents on synthetic telemetry (mock LLM, no services needed)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import BaseModel

from backend.agents.base_agent import AgentContext, BaseAgent
from backend.agents.predictive_analysis_agent import PredictiveAnalysisAgent, PredictiveInput
from backend.agents.reporting_agent import ReportingAgent, ReportingInput
from backend.agents.root_cause_agent import RootCauseAgent, RootCauseInput
from backend.models.enums import EvidenceKind, RiskLevel, Severity
from backend.schemas.agent_schema import Evidence, KnowledgeHit, TimelineEntry
from backend.services.report_service import render_html, render_pdf
from backend.simulation.scenario_generator import SCENARIOS
from backend.simulation.simulated_services import SimulatedEnvironment
from backend.tests.unit.helpers import investigate, make_context
from backend.utils.exceptions import AgentExecutionError
from backend.utils.helpers import utcnow


async def test_monitoring_quiet_environment_raises_no_alert() -> None:
    inv = await investigate(None)
    assert inv.monitoring.alert.incident_detected is False
    assert inv.monitoring.evidence == []


async def test_monitoring_detects_payment_500_as_p1() -> None:
    inv = await investigate("payment_http_500")
    alert = inv.monitoring.alert
    assert alert.incident_detected and alert.service == "payment-api"
    assert alert.incident_type == "HTTP_500_SPIKE" and alert.severity == Severity.P1
    assert alert.error_rate and alert.error_rate > 25
    assert any("error_rate_high" in e.signals for e in inv.monitoring.evidence)


async def test_anomaly_agent_finds_memory_trend() -> None:
    inv = await investigate("memory_exhaustion")
    assert inv.anomalies is not None
    trend = [a for a in inv.anomalies.anomalies if a.method == "trend" and a.metric == "memory_pct"]
    assert trend and trend[0].service == "orders-api"
    assert any("memory_rising" in e.signals for e in inv.anomalies.evidence)


async def test_log_agent_cites_real_log_lines() -> None:
    inv = await investigate("db_pool_exhaustion")
    assert inv.logs is not None
    pool = [c for c in inv.logs.error_patterns if c.category == "db_pool_timeout"]
    assert pool and pool[0].count >= 5
    window = inv.env.logs(inv.monitoring.alert.timestamp - timedelta(minutes=16), inv.env.now())
    real_ids = {r.id for r in window}
    for evidence in inv.logs.evidence:
        for ref in evidence.source_ref.split(","):
            assert ref in real_ids, f"evidence cites unknown log line {ref}"


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
@pytest.mark.parametrize("severity", [Severity.P1, Severity.P3])
async def test_root_cause_matches_hidden_ground_truth(scenario: str, severity: Severity) -> None:
    inv = await investigate(scenario, severity)
    assert inv.monitoring.alert.incident_detected, "fault should be detected"
    assert inv.rca is not None
    assert inv.rca.primary_cause_id == SCENARIOS[scenario].expected_cause
    assert inv.rca.sufficient_evidence
    assert inv.rca.supporting_evidence, "a conclusion must cite evidence"


async def test_dependency_failure_targets_the_slow_dependency() -> None:
    inv = await investigate("slow_api")
    assert inv.rca and inv.rca.target_service == "auth-service"


async def test_historical_evidence_alone_never_reaches_confidence() -> None:
    inv = await investigate(None)
    ctx = inv.ctx
    alert = (await investigate("db_pool_exhaustion")).monitoring.alert
    generic = Evidence(kind=EvidenceKind.METRIC, produced_by="monitoring", service="payment-api",
                       source_ref="x", content="errors high", signals=["error_rate_high"])
    history = [KnowledgeHit(source_type="incident", ref_id="INC-2026-0001", title="old", snippet="pool",
                            similarity=0.95, source="INC-2026-0001", root_cause="db_connection_exhaustion")]
    out = await RootCauseAgent().execute(ctx, RootCauseInput(alert=alert, evidence=[generic], knowledge=history))
    assert out.confidence <= 0.30
    assert not out.sufficient_evidence
    assert out.diagnostic_requests, "insufficient evidence must request diagnostics"


async def test_single_evidence_kind_is_capped() -> None:
    inv = await investigate(None)
    alert = (await investigate("db_pool_exhaustion")).monitoring.alert
    only_metrics = [Evidence(kind=EvidenceKind.METRIC, produced_by="monitoring", service="payment-api",
                             source_ref="x", content="pool 100%", signals=["pool_saturated"], weight=1.5)]
    out = await RootCauseAgent().execute(inv.ctx, RootCauseInput(alert=alert, evidence=only_metrics))
    assert out.primary_cause_id == "db_connection_exhaustion"
    assert out.confidence <= 0.60 and not out.sufficient_evidence
    assert "check_db_connectivity" in out.diagnostic_requests


async def test_predictive_flags_memory_exhaustion_risk_as_estimate() -> None:
    env = SimulatedEnvironment(seed=3)
    env.inject("memory_exhaustion", Severity.P2, "r")
    ctx, _ = make_context(env)
    out = await PredictiveAnalysisAgent().execute(ctx, PredictiveInput(services=["orders-api"], history_minutes=30))
    memory = [f for f in out.forecasts if f.metric == "memory_pct"]
    assert memory and memory[0].risk_level in {RiskLevel.CRITICAL, RiskLevel.HIGH}
    assert "not a prediction of certain failure" in memory[0].note or "Estimate" in memory[0].note
    assert "orders-api" in out.services_needing_attention


async def test_predictive_quiet_environment_has_no_risks() -> None:
    ctx, _ = make_context(SimulatedEnvironment(seed=5))
    out = await PredictiveAnalysisAgent().execute(ctx, PredictiveInput(history_minutes=60))
    assert out.forecasts == []


async def test_reporting_builds_json_html_and_pdf() -> None:
    inv = await investigate("db_pool_exhaustion")
    assert inv.rca is not None
    now = utcnow()
    report = await ReportingAgent().execute(inv.ctx, ReportingInput(
        incident_id="test-incident", incident_code="INC-2026-0001", title="Pool exhaustion",
        severity=Severity.P1, status="resolved", detected_at=now - timedelta(minutes=4), resolved_at=now,
        alert=inv.monitoring.alert, anomalies=inv.anomalies, logs=inv.logs, root_cause=inv.rca,
        timeline=[TimelineEntry(ts=now, agent="monitoring", event="Incident detected")],
        evidence=inv.monitoring.evidence,
    ))
    assert report.root_cause == "Database connection pool exhaustion"
    assert report.resolution_seconds == pytest.approx(240, abs=1)
    assert report.preventive_recommendations
    html = render_html(report)
    assert "INC-2026-0001" in html and "<script" not in html
    assert render_pdf(report).startswith(b"%PDF")


async def test_execution_records_written_for_each_agent() -> None:
    inv = await investigate("high_cpu")
    agents = {r["agent_name"] for r in inv.records}
    assert {"monitoring", "anomaly_detection", "log_analysis", "root_cause"} <= agents
    assert all(r["status"] == "completed" for r in inv.records)


class _In(BaseModel):
    x: int = 1


class _Out(BaseModel):
    y: int


class FlakyAgent(BaseAgent[_In, _Out]):
    name = "flaky"
    display_name = "Flaky"
    max_retries = 2

    def __init__(self, fail_times: int) -> None:
        super().__init__()
        self.fail_times = fail_times
        self.calls = 0

    async def run(self, ctx: AgentContext, inp: _In) -> _Out:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("transient")
        return _Out(y=inp.x)

    def summarize(self, out: _Out) -> tuple[str, float | None, list[str]]:
        return "ok", None, []


async def test_base_agent_retries_then_succeeds() -> None:
    ctx, records = make_context(SimulatedEnvironment())
    agent = FlakyAgent(fail_times=2)
    out = await agent.execute(ctx, _In(x=5))
    assert out.y == 5 and agent.calls == 3
    assert [r["status"] for r in records] == ["failed", "failed", "completed"]


async def test_base_agent_gives_up_and_publishes_failure() -> None:
    ctx, _ = make_context(SimulatedEnvironment())
    with pytest.raises(AgentExecutionError):
        await FlakyAgent(fail_times=10).execute(ctx, _In())
    assert ctx.bus.history[-1].event_type == "agent_failed"
