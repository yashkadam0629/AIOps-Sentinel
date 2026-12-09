"""API request/response models for incidents, simulations and reports."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.models.enums import IncidentStatus, RunMode, Severity


class IncidentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    code: str
    title: str
    severity: Severity
    status: IncidentStatus
    mode: RunMode
    service: str | None
    affected_services: list[str]
    priority_score: float
    detected_at: datetime
    resolved_at: datetime | None
    resolution_seconds: float | None
    root_cause: str | None
    confidence: float | None


class IncidentList(BaseModel):
    items: list[IncidentSummary]
    total: int
    page: int
    page_size: int


class IncidentDetail(IncidentSummary):
    description: str
    incident_type: str
    correlation_key: str | None
    alerts: list[dict[str, Any]]
    root_cause_analyses: list[dict[str, Any]]
    actions: list[dict[str, Any]]
    approvals: list[dict[str, Any]]
    report_id: str | None
    workflow: dict[str, Any]
    simulation: dict[str, Any] | None
    dependency_impact: list[str]
    recent_deployments: list[dict[str, Any]]


class SimulateRequest(BaseModel):
    scenario: str
    severity: Severity = Severity.P1
    mode: Literal["synthetic", "live", "auto"] = "synthetic"


class SimulateResponse(BaseModel):
    run_id: str
    scenario: str
    severity: str
    mode: str
    incident_id: str | None
    incident_code: str | None
    thread_id: str | None
    message: str


class DecisionRequest(BaseModel):
    comment: str | None = Field(default=None, max_length=2000)


class TimelineItem(BaseModel):
    seq: int
    ts: datetime
    agent: str | None
    event_type: str
    summary: str
    payload: dict[str, Any]
