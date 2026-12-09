"""Agent 1: Monitoring.

Evaluates the detection rules (rules/detection_rules.yaml) against the latest
samples of every monitored service. A rule fires only when it is breached for N
consecutive samples, which filters single-sample spikes. Breaches on services that
are connected in the dependency graph are grouped into one alert.

Purely deterministic: no LLM call is needed to compare numbers with thresholds.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from backend.agents.base_agent import AgentContext, BaseAgent
from backend.config import RULES_DIR
from backend.models.enums import EvidenceKind, Severity
from backend.schemas.agent_schema import Evidence, IncidentAlert, MonitoringOutput, RuleBreach
from backend.simulation.topology import MONITORED_SERVICES

SEVERITY_ORDER = {Severity.P1: 1, Severity.P2: 2, Severity.P3: 3, Severity.P4: 4}

RULE_SIGNALS = {
    "high_error_rate": "error_rate_high",
    "high_latency": "latency_high",
    "high_cpu": "cpu_high",
    "high_memory": "memory_high",
    "high_disk": "disk_high",
    "db_pool_saturation": "pool_saturated",
    "service_unavailable": "unavailable",
}

DESCRIPTIONS = {
    "HTTP_500_SPIKE": "{name} is experiencing an abnormal increase in server errors ({value:.1f}% of requests).",
    "HIGH_LATENCY": "{name} response time is abnormally high (p95 {value:.0f} ms).",
    "HIGH_CPU": "{name} CPU utilisation is critically high ({value:.0f}%).",
    "MEMORY_EXHAUSTION": "{name} memory usage is close to exhaustion ({value:.0f}%).",
    "DISK_EXHAUSTION": "{name} disk usage is close to full ({value:.0f}%).",
    "DB_POOL_EXHAUSTION": "{name} database connection pool is saturated ({value:.0f}% in use).",
    "SERVICE_UNAVAILABLE": "{name} is not responding to health checks.",
}


@lru_cache(maxsize=1)
def load_rules(path: Path = RULES_DIR / "detection_rules.yaml") -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


class MonitoringInput(BaseModel):
    services: list[str] = Field(default_factory=lambda: list(MONITORED_SERVICES))


def _escalate(sev: Severity) -> Severity:
    return {Severity.P4: Severity.P3, Severity.P3: Severity.P2, Severity.P2: Severity.P1}.get(sev, Severity.P1)


class MonitoringAgent(BaseAgent[MonitoringInput, MonitoringOutput]):
    name = "monitoring"
    display_name = "Monitoring Agent"
    responsibility = "Watches service metrics and raises structured incident alerts with a severity."
    timeout_seconds = 30

    async def run(self, ctx: AgentContext, inp: MonitoringInput) -> MonitoringOutput:
        rules = load_rules()
        needed = int(rules.get("consecutive_samples", 2))
        metrics_src = ctx.telemetry.metrics
        now = metrics_src.now()
        start = now - timedelta(seconds=15 * (needed + 1))
        snapshot = await metrics_src.snapshot(inp.services)

        breaches: list[RuleBreach] = []
        for service in inp.services:
            for rule in rules["rules"]:
                points = await metrics_src.series(service, rule["metric"], start, now)
                recent = [p for p in points][-needed:]
                if len(recent) < needed:
                    continue
                breach = self._evaluate(rule, service, recent, needed)
                if breach is not None:
                    breaches.append(breach)

        if not breaches:
            return MonitoringOutput(
                alert=IncidentAlert(incident_detected=False, timestamp=now, snapshot=snapshot,
                                    description="All monitored services are within thresholds."),
                checked_services=len(inp.services),
            )

        breaches.sort(key=lambda b: (SEVERITY_ORDER[b.severity], -b.value / max(b.threshold, 1e-9)))
        primary = breaches[0]
        rule_by_name = {r["name"]: r for r in rules["rules"]}
        incident_type = rule_by_name[primary.rule]["incident_type"]
        # Group every breach whose service is connected to the primary one.
        grouped = [b for b in breaches if ctx.topology.connected(primary.service, b.service)]
        affected = sorted({b.service for b in grouped})

        severity = min((b.severity for b in grouped), key=lambda s: SEVERITY_ORDER[s])
        tier1_hit = {s for s in affected if ctx.topology.tier(s) == 1}
        if rules.get("tier1_escalation", True) and len(tier1_hit) >= 2 and severity != Severity.P1:
            severity = _escalate(severity)

        info = ctx.topology.services.get(primary.service)
        name = info.display_name if info else primary.service
        description = DESCRIPTIONS.get(incident_type, "{name} breached {rule}.").format(
            name=name, value=primary.value, rule=primary.rule)
        if len(affected) > 1:
            description += f" Related symptoms on: {', '.join(s for s in affected if s != primary.service)}."

        evidence = self._evidence(ctx, grouped, snapshot, primary.service)
        confidence = min(1.0, 0.6 + 0.1 * len(grouped))
        alert = IncidentAlert(
            incident_detected=True,
            service=primary.service,
            incident_type=incident_type,
            severity=severity,
            error_rate=snapshot.get(primary.service, {}).get("error_rate_pct"),
            timestamp=now,
            description=description,
            affected_services=affected,
            breaches=grouped,
            snapshot=snapshot,
            confidence=round(confidence, 2),
            correlation_key=f"{primary.service}:{incident_type}",
        )
        return MonitoringOutput(alert=alert, evidence=evidence, checked_services=len(inp.services))

    @staticmethod
    def _evaluate(rule: dict[str, Any], service: str, recent: list[Any], needed: int) -> RuleBreach | None:
        above = rule["direction"] == "above"
        matched: tuple[Severity, float] | None = None
        # Strictest level first (P1, then P2, ...).
        for level in sorted(rule["levels"], key=lambda s: SEVERITY_ORDER[Severity(s)]):
            threshold = float(rule["levels"][level])
            if all((p.value > threshold) if above else (p.value < threshold) for p in recent):
                matched = (Severity(level), threshold)
                break
        if matched is None:
            return None
        return RuleBreach(service=service, rule=rule["name"], metric=rule["metric"], value=recent[-1].value,
                          threshold=matched[1], severity=matched[0], consecutive=needed,
                          observed_at=recent[-1].ts)

    @staticmethod
    def _evidence(ctx: AgentContext, breaches: list[RuleBreach], snapshot: dict[str, dict[str, float]],
                  primary: str) -> list[Evidence]:
        src = ctx.telemetry.metrics
        ev: list[Evidence] = []
        for b in breaches:
            ev.append(Evidence(
                kind=EvidenceKind.METRIC, produced_by="monitoring", service=b.service,
                source_ref=src.describe_query(b.service, b.metric),
                content=f"{b.service} {b.metric} = {b.value:g} (threshold {b.threshold:g}, "
                        f"{b.consecutive} consecutive samples)",
                signals=[RULE_SIGNALS[b.rule]], data={"metric": b.metric, "value": b.value,
                                                     "threshold": b.threshold, "severity": b.severity.value},
                weight=1.0, observed_at=b.observed_at,
            ))
        # Dependencies of the primary service that are themselves slow.
        slow = {b.service for b in breaches if b.rule == "high_latency"}
        for dep in ctx.topology.dependencies_of(primary):
            if dep in slow:
                ev.append(Evidence(
                    kind=EvidenceKind.METRIC, produced_by="monitoring", service=dep,
                    source_ref=src.describe_query(dep, "latency_p95_ms"),
                    content=f"{primary} depends on {dep}, whose p95 latency is "
                            f"{snapshot.get(dep, {}).get('latency_p95_ms', 0):.0f} ms",
                    signals=["dependency_latency_high"], data={"dependency": dep}, weight=1.0,
                ))
        # Normal readings are evidence too: they rule hypotheses out.
        breached_metrics = {(b.service, b.metric) for b in breaches}
        for svc in {b.service for b in breaches if b.rule == "high_error_rate"}:
            pool = snapshot.get(svc, {}).get("db_pool_used_pct")
            if pool is not None and pool < 70 and (svc, "db_pool_used_pct") not in breached_metrics:
                ev.append(Evidence(
                    kind=EvidenceKind.METRIC, produced_by="monitoring", service=svc,
                    source_ref=src.describe_query(svc, "db_pool_used_pct"),
                    content=f"{svc} database pool usage is normal ({pool:.0f}%)",
                    signals=["pool_normal"], data={"value": pool}, weight=0.8,
                ))
        db = snapshot.get("shop-db")
        if db and db.get("availability", 0) >= 1 and db.get("latency_p95_ms", 0) < 100:
            ev.append(Evidence(
                kind=EvidenceKind.METRIC, produced_by="monitoring", service="shop-db",
                source_ref=src.describe_query("shop-db", "availability"),
                content=f"shop-db is up and answering queries in {db.get('latency_p95_ms', 0):.0f} ms",
                signals=["db_healthy"], data=db, weight=0.8,
            ))
        elif db and db.get("availability", 1) < 1:
            ev.append(Evidence(
                kind=EvidenceKind.METRIC, produced_by="monitoring", service="shop-db",
                source_ref=src.describe_query("shop-db", "availability"),
                content="shop-db is not responding", signals=["db_down"], data=db, weight=1.2,
            ))
        return ev

    def summarize(self, out: MonitoringOutput) -> tuple[str, float | None, list[str]]:
        a = out.alert
        if not a.incident_detected:
            return f"No incident ({out.checked_services} services checked)", None, []
        return f"{a.severity} {a.incident_type} on {a.service}: {a.description}", a.confidence, [
            e.key for e in out.evidence]


def time_window(alert_ts: datetime, minutes_before: int = 15) -> tuple[datetime, datetime]:
    return alert_ts - timedelta(minutes=minutes_before), alert_ts
