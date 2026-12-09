"""Structured inputs and outputs exchanged between agents.

Every agent's output is one of these Pydantic models; they are stored in the
LangGraph state and persisted as JSONB. Evidence objects are the shared currency:
conclusions cite `Evidence.key` values and nothing else.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.models.enums import ActionTier, EvidenceKind, RiskLevel, Severity
from backend.utils.helpers import short_id, utcnow

# --------------------------------------------------------------------------- evidence


class Evidence(BaseModel):
    """One verifiable fact an agent observed, with a pointer to where it came from."""

    key: str = Field(default_factory=lambda: short_id("ev", 8))
    kind: EvidenceKind
    produced_by: str
    source_ref: str  # PromQL / log line id / chunk id / action id
    content: str  # human-readable statement of the fact
    signals: list[str] = Field(default_factory=list)  # machine tags used by root-cause scoring
    service: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    weight: float = Field(default=1.0, ge=0.0, le=3.0)
    is_current: bool = True  # False for historical incidents / documents
    observed_at: datetime = Field(default_factory=utcnow)


# --------------------------------------------------------------------------- telemetry


class MetricPoint(BaseModel):
    ts: datetime
    value: float


class LogRecord(BaseModel):
    id: str
    ts: datetime
    service: str
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
    message: str
    logger: str = "app"
    extra: dict[str, Any] = Field(default_factory=dict)


ServiceSnapshot = dict[str, float]  # metric name -> latest value


# --------------------------------------------------------------------------- monitoring


class RuleBreach(BaseModel):
    service: str
    rule: str
    metric: str
    value: float
    threshold: float
    severity: Severity
    consecutive: int
    observed_at: datetime


class IncidentAlert(BaseModel):
    incident_detected: bool
    service: str | None = None
    incident_type: str | None = None
    severity: Severity | None = None
    error_rate: float | None = None
    timestamp: datetime = Field(default_factory=utcnow)
    description: str = ""
    affected_services: list[str] = Field(default_factory=list)
    breaches: list[RuleBreach] = Field(default_factory=list)
    snapshot: dict[str, ServiceSnapshot] = Field(default_factory=dict)
    confidence: float = 0.0
    correlation_key: str | None = None


class MonitoringOutput(BaseModel):
    alert: IncidentAlert
    evidence: list[Evidence] = Field(default_factory=list)
    checked_services: int = 0


# --------------------------------------------------------------------------- anomaly detection


class Anomaly(BaseModel):
    service: str
    metric: str
    value: float
    baseline: float
    score: float  # |z| for statistical methods, 0..1 for isolation forest
    method: Literal["zscore", "ewma", "isolation_forest", "trend"]
    direction: Literal["up", "down"]
    ts: datetime
    detail: str = ""


class AnomalyOutput(BaseModel):
    anomalies: list[Anomaly] = Field(default_factory=list)
    explanation: str = ""
    evidence: list[Evidence] = Field(default_factory=list)
    confidence: float = 0.0


# --------------------------------------------------------------------------- log analysis


class LogCluster(BaseModel):
    cluster_id: str
    template: str
    category: str  # classifier result or "unclassified"
    level: str
    count: int
    services: list[str]
    first_seen: datetime
    last_seen: datetime
    sample_ids: list[str]
    sample_message: str


class LogAnalysisOutput(BaseModel):
    identified_errors: list[str] = Field(default_factory=list)
    error_patterns: list[LogCluster] = Field(default_factory=list)
    affected_services: list[str] = Field(default_factory=list)
    possible_causes: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    confidence: float = 0.0
    lines_analyzed: int = 0
    summary: str = ""


class LogInterpretation(BaseModel):
    """LLM output for clusters the regex classifiers could not label."""

    cluster_id: str
    likely_category: str = "unclassified"
    explanation: str = ""


class LogInterpretationBatch(BaseModel):
    items: list[LogInterpretation] = Field(default_factory=list)


# --------------------------------------------------------------------------- RAG


class KnowledgeHit(BaseModel):
    source_type: Literal["document", "incident"]
    ref_id: str
    title: str
    snippet: str
    similarity: float
    source: str  # filename or incident code
    page: int | None = None
    root_cause: str | None = None
    resolution_steps: list[str] = Field(default_factory=list)
    shared_patterns: list[str] = Field(default_factory=list)
    differing_patterns: list[str] = Field(default_factory=list)
    historical: bool = True


class RagOutput(BaseModel):
    query: str = ""
    hits: list[KnowledgeHit] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    summary: str = ""


# --------------------------------------------------------------------------- root cause


class Hypothesis(BaseModel):
    cause: str  # cause id from the catalog
    label: str
    score: float
    confidence: float
    supporting: list[str] = Field(default_factory=list)  # evidence keys
    contradicting: list[str] = Field(default_factory=list)
    historical_support: list[str] = Field(default_factory=list)
    reasoning: str = ""


class RootCauseOutput(BaseModel):
    primary_cause: str
    primary_cause_id: str
    alternative_causes: list[Hypothesis] = Field(default_factory=list)
    confidence: float
    supporting_evidence: list[str] = Field(default_factory=list)
    contradicting_evidence: list[str] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    diagnostic_requests: list[str] = Field(default_factory=list)  # read-only action ids
    investigation_summary: str = ""
    sufficient_evidence: bool = False
    ranked: list[Hypothesis] = Field(default_factory=list)
    target_service: str | None = None
    new_evidence: list[Evidence] = Field(default_factory=list)  # evidence gathered by this agent (deployments)


class RootCauseNarrative(BaseModel):
    """What the LLM may write: prose only, no numbers that drive decisions."""

    investigation_summary: str
    reasoning_per_cause: dict[str, str] = Field(default_factory=dict)


# --------------------------------------------------------------------------- remediation


class ActionProposal(BaseModel):
    proposal_id: str = Field(default_factory=lambda: short_id("act", 8))
    action_id: str
    tier: ActionTier
    target_service: str
    params: dict[str, Any] = Field(default_factory=dict)
    rationale: str = ""
    risks: list[str] = Field(default_factory=list)
    expected_outcome: str = ""
    requires_approval: bool = True
    policy_reason: str = ""
    evidence_keys: list[str] = Field(default_factory=list)


class RemediationPlan(BaseModel):
    cause_id: str
    proposals: list[ActionProposal] = Field(default_factory=list)
    summary: str = ""


class ExecutionResult(BaseModel):
    proposal_id: str
    action_id: str
    target_service: str
    ok: bool
    status: Literal["succeeded", "failed", "timed_out", "rejected", "skipped", "rolled_back"]
    detail: str
    attempts: int = 1
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime = Field(default_factory=utcnow)
    output: dict[str, Any] = Field(default_factory=dict)
    approved_by: str | None = None


class VerificationCheck(BaseModel):
    service: str
    metric: str
    values: list[float]
    threshold: float
    passed: bool


class VerificationResult(BaseModel):
    recovered: bool
    checks: list[VerificationCheck] = Field(default_factory=list)
    health_ok: bool = False
    detail: str = ""
    verified_at: datetime = Field(default_factory=utcnow)


class DiagnosticResult(BaseModel):
    action_id: str
    service: str
    ok: bool
    detail: str
    data: dict[str, Any] = Field(default_factory=dict)
    evidence: list[Evidence] = Field(default_factory=list)


# --------------------------------------------------------------------------- predictive


class RiskForecast(BaseModel):
    service: str
    metric: str
    risk_level: RiskLevel
    current_value: float
    threshold: float
    slope_per_hour: float
    eta_low: datetime | None = None
    eta_high: datetime | None = None
    method: str
    recommendation: str
    note: str = "Estimate based on recent trend; not a prediction of certain failure."


class PredictiveOutput(BaseModel):
    forecasts: list[RiskForecast] = Field(default_factory=list)
    services_needing_attention: list[str] = Field(default_factory=list)
    summary: str = ""


# --------------------------------------------------------------------------- reporting


class ReportNarrative(BaseModel):
    executive_summary: str
    preventive_recommendations: list[str] = Field(default_factory=list)


class TimelineEntry(BaseModel):
    ts: datetime
    agent: str | None = None
    event: str
    detail: str = ""


class IncidentReportData(BaseModel):
    incident_id: str
    incident_code: str
    title: str
    severity: Severity
    status: str
    affected_services: list[str]
    detected_at: datetime
    resolved_at: datetime | None
    resolution_seconds: float | None
    timeline: list[TimelineEntry]
    monitoring_findings: list[str]
    anomaly_findings: list[str]
    log_findings: list[str]
    historical_findings: list[str]
    root_cause: str
    confidence: float
    supporting_evidence: list[str]
    actions_recommended: list[str]
    actions_approved: list[str]
    actions_executed: list[str]
    recovery_verification: str
    executive_summary: str
    preventive_recommendations: list[str]
    generated_at: datetime = Field(default_factory=utcnow)
