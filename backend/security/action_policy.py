"""Decides whether a proposed action may run automatically or needs approval.

The safety-critical rules are code, not configuration, so no settings change and
nothing an agent produces can switch them off:

1. Unknown actions are rejected.
2. READ_ONLY  -> automatic.
3. HIGH_RISK  -> always requires approval by an approver/admin.
4. LOW_RISK   -> automatic only if AUTO_REMEDIATE_LOW_RISK is on AND a rule in
                 rules/action_policy.yaml matches AND it is not a P1 on a tier-1 service.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from backend.config import RULES_DIR, get_settings
from backend.models.enums import ActionTier, Severity, UserRole
from backend.remediation.registry import get_action
from backend.utils.exceptions import PolicyViolationError

SEVERITY_RANK = {Severity.P1: 1, Severity.P2: 2, Severity.P3: 3, Severity.P4: 4}


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    requires_approval: bool
    required_role: UserRole | None
    reason: str


@lru_cache(maxsize=1)
def load_policy(path: Path = RULES_DIR / "action_policy.yaml") -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def reload_policy() -> None:
    load_policy.cache_clear()


def scale_bounds(service: str) -> tuple[int, int]:
    limits = load_policy().get("scale_limits", {})
    entry = limits.get(service) or limits.get("default") or {"min": 1, "max": 4}
    return int(entry["min"]), int(entry["max"])


def evaluate(action_id: str, target: str, params: dict[str, Any], severity: Severity,
             service_tier: int, *, auto_low_risk: bool | None = None) -> PolicyDecision:
    spec = get_action(action_id)  # raises PolicyViolationError for unknown actions
    spec.validate_params(params)

    if action_id == "scale_service":
        low, high = scale_bounds(target)
        replicas = int(params.get("replicas", low))
        if not low <= replicas <= high:
            raise PolicyViolationError(f"replicas={replicas} outside the allowed range {low}-{high} for {target}")

    if spec.tier == ActionTier.READ_ONLY:
        return PolicyDecision(True, False, None, "read-only diagnostic: runs automatically")

    if spec.tier == ActionTier.HIGH_RISK:
        return PolicyDecision(True, True, UserRole.APPROVER, "high-risk action: human approval is always required")

    # LOW_RISK
    enabled = get_settings().auto_remediate_low_risk if auto_low_risk is None else auto_low_risk
    if not enabled:
        return PolicyDecision(True, True, UserRole.OPERATOR,
                              "low-risk action: automatic remediation is disabled (AUTO_REMEDIATE_LOW_RISK=false)")
    if severity == Severity.P1 and service_tier == 1:
        return PolicyDecision(True, True, UserRole.OPERATOR,
                              "low-risk action on a tier-1 service during a P1 incident: approval required")
    for rule in load_policy().get("auto_low_risk_rules", []):
        if rule.get("action") != action_id or target not in rule.get("services", []):
            continue
        max_sev = Severity(rule.get("max_severity", "P3"))
        if SEVERITY_RANK[severity] >= SEVERITY_RANK[max_sev]:
            return PolicyDecision(True, False, None, f"low-risk action allowed automatically by policy rule "
                                                     f"({action_id} on {target}, severity {severity.value})")
    return PolicyDecision(True, True, UserRole.OPERATOR, "low-risk action: no policy rule allows automatic execution")


def role_can_approve(role: UserRole, required: UserRole | None) -> bool:
    order = {UserRole.VIEWER: 0, UserRole.OPERATOR: 1, UserRole.APPROVER: 2, UserRole.ADMIN: 3}
    return order[role] >= order[required or UserRole.APPROVER] and role != UserRole.VIEWER
