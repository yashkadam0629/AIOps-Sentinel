"""Shared state of the incident workflow.

The state is checkpointed to PostgreSQL after every node, so it holds plain JSON
(model_dump(mode="json")) rather than live objects; nodes re-validate into the
Pydantic schemas when they read. Append-only fields use reducers so parallel or
repeated nodes add to them instead of overwriting.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


def add_evidence(existing: list[dict[str, Any]] | None, new: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Append evidence, de-duplicated by key."""
    existing = list(existing or [])
    seen = {e["key"] for e in existing}
    for item in new or []:
        if item["key"] not in seen:
            existing.append(item)
            seen.add(item["key"])
    return existing


def merge_counters(existing: dict[str, int] | None, new: dict[str, int] | None) -> dict[str, int]:
    merged = dict(existing or {})
    merged.update(new or {})
    return merged


class IncidentState(TypedDict, total=False):
    # identity
    thread_id: str
    mode: str  # live | synthetic | replay
    simulation_run_id: str | None
    incident_id: str | None
    incident_code: str | None
    duplicate_of: str | None

    # agent outputs (JSON)
    alert: dict[str, Any] | None
    anomalies: dict[str, Any] | None
    logs: dict[str, Any] | None
    knowledge: dict[str, Any] | None
    rca: dict[str, Any] | None
    plan: dict[str, Any] | None
    pending_proposal: dict[str, Any] | None
    verification: dict[str, Any] | None
    report_id: str | None

    # append-only history
    evidence: Annotated[list[dict[str, Any]], add_evidence]
    diagnostics: Annotated[list[dict[str, Any]], operator.add]
    executions: Annotated[list[dict[str, Any]], operator.add]
    decisions: Annotated[list[dict[str, Any]], operator.add]
    tried: Annotated[list[str], operator.add]
    excluded_causes: Annotated[list[str], operator.add]
    errors: Annotated[list[dict[str, Any]], operator.add]
    counters: Annotated[dict[str, int], merge_counters]

    # lifecycle
    status: str
    escalation_reason: str | None
    fatal_error: str | None
    route_hint: str | None  # set by verify: report | plan | reinvestigate | escalate
