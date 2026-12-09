"""Intelligent incident prioritisation.

priority = severity + business impact + breadth + customer impact (+ duration while open)

The score orders the incident list; severity stays the primary signal.
"""

from __future__ import annotations

from datetime import datetime

from backend.models.enums import Severity
from backend.simulation.topology import DEFAULT_TOPOLOGY, Topology
from backend.utils.helpers import utcnow

SEVERITY_POINTS = {Severity.P1: 40, Severity.P2: 30, Severity.P3: 20, Severity.P4: 10}
CUSTOMER_FACING = {"payment-api", "orders-api", "api-gateway", "frontend", "auth-service"}


def priority_score(severity: Severity, affected: list[str], detected_at: datetime | None = None,
                   topology: Topology = DEFAULT_TOPOLOGY) -> float:
    score = float(SEVERITY_POINTS.get(severity, 10))
    tier1 = [s for s in affected if topology.tier(s) == 1]
    score += 8 * min(len(tier1), 3)  # business impact
    blast = set()
    for s in affected:
        blast.update(topology.blast_radius(s))
    score += 3 * min(len(blast | set(affected)), 5)  # number of services affected, directly or downstream
    if any(s in CUSTOMER_FACING for s in affected):
        score += 10  # customer impact
    if detected_at is not None:
        minutes_open = (utcnow() - detected_at).total_seconds() / 60
        score += min(minutes_open / 10, 10)  # duration
    return round(min(score, 100.0), 1)
