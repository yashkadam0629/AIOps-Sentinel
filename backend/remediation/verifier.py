"""Recovery verification.

After an action, wait for fresh samples, then require every originally breached
metric to be back inside its recovery threshold for 3 consecutive samples, plus a
passing health check on the primary service. Only then is the incident resolved.
"""

from __future__ import annotations

from datetime import timedelta

from backend.agents.monitoring_agent import load_rules
from backend.schemas.agent_schema import IncidentAlert, VerificationCheck, VerificationResult
from backend.sources.base import Telemetry

REQUIRED_SAMPLES = 3
SETTLE_SECONDS = 90  # long enough for 3 fresh 15 s samples after a recovery transition


async def verify_recovery(telemetry: Telemetry, alert: IncidentAlert, settle_seconds: float = SETTLE_SECONDS,
                          target_service: str | None = None) -> VerificationResult:
    await telemetry.metrics.wait(settle_seconds)
    rules = {r["metric"]: r for r in load_rules()["rules"]}
    now = telemetry.metrics.now()
    start = now - timedelta(seconds=15 * (REQUIRED_SAMPLES + 1))

    pairs = {(b.service, b.metric) for b in alert.breaches}
    checks: list[VerificationCheck] = []
    for service, metric in sorted(pairs):
        rule = rules[metric]
        points = (await telemetry.metrics.series(service, metric, start, now))[-REQUIRED_SAMPLES:]
        values = [round(p.value, 2) for p in points]
        if "ok_below" in rule:
            threshold = float(rule["ok_below"])
            passed = len(values) == REQUIRED_SAMPLES and all(v < threshold for v in values)
        else:
            threshold = float(rule["ok_above"])
            passed = len(values) == REQUIRED_SAMPLES and all(v > threshold for v in values)
        checks.append(VerificationCheck(service=service, metric=metric, values=values, threshold=threshold,
                                        passed=passed))

    health_targets = [s for s in {alert.service, target_service} if s]
    health_ok = True
    for svc in health_targets:
        health = await telemetry.infra.health(svc)
        health_ok = health_ok and bool(health.get("healthy"))

    recovered = all(c.passed for c in checks) and health_ok
    failing = [f"{c.service} {c.metric} {c.values} (needs {'<' if 'ok_below' in rules[c.metric] else '>'}"
               f" {c.threshold:g})" for c in checks if not c.passed]
    detail = ("All breached metrics back within thresholds for 3 consecutive samples and health checks pass."
              if recovered else "Not recovered: " + ("; ".join(failing) if failing else "health check failing"))
    return VerificationResult(recovered=recovered, checks=checks, health_ok=health_ok, detail=detail, verified_at=now)
