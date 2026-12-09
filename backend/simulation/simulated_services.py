"""Synthetic ShopStack environment.

Metrics and logs are pure functions of time, the random seed and the active
faults, so any time window can be queried (history included) and every run with
the same seed is reproducible. Remediation actions change the environment's state
(clear a fault, roll back a version, add a replica), and later telemetry reflects
that, so recovery is observed rather than assumed.

The clock is virtual: `advance()` moves time forward instantly so that recovery
verification does not need to wait in real time during tests and demos.
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from random import Random
from typing import Any

from backend.models.enums import Severity
from backend.schemas.agent_schema import LogRecord
from backend.simulation.scenario_generator import (
    INTENSITY,
    ScenarioSpec,
    get_scenario,
    sine_daily,
    smooth_noise,
)
from backend.simulation.topology import MONITORED_SERVICES
from backend.utils.helpers import utcnow

TICK_SECONDS = 15
METRICS: tuple[str, ...] = (
    "error_rate_pct",
    "latency_p95_ms",
    "request_rate_rps",
    "cpu_pct",
    "memory_pct",
    "disk_pct",
    "db_pool_used_pct",
    "availability",
)
PCT_METRICS = {"error_rate_pct", "cpu_pct", "memory_pct", "disk_pct", "db_pool_used_pct"}

BASELINES: dict[str, dict[str, float]] = {
    "payment-api": {"error_rate_pct": 0.4, "latency_p95_ms": 180, "request_rate_rps": 45, "cpu_pct": 32,
                    "memory_pct": 48, "disk_pct": 55, "db_pool_used_pct": 35, "availability": 1},
    "orders-api": {"error_rate_pct": 0.3, "latency_p95_ms": 220, "request_rate_rps": 60, "cpu_pct": 35,
                   "memory_pct": 42, "disk_pct": 61, "db_pool_used_pct": 30, "availability": 1},
    "auth-service": {"error_rate_pct": 0.2, "latency_p95_ms": 90, "request_rate_rps": 120, "cpu_pct": 25,
                     "memory_pct": 38, "disk_pct": 40, "db_pool_used_pct": 20, "availability": 1},
    "shop-db": {"error_rate_pct": 0.0, "latency_p95_ms": 12, "request_rate_rps": 300, "cpu_pct": 30,
                "memory_pct": 60, "disk_pct": 45, "db_pool_used_pct": 45, "availability": 1},
    "payment-gateway": {"error_rate_pct": 0.5, "latency_p95_ms": 350, "request_rate_rps": 40, "cpu_pct": 20,
                        "memory_pct": 30, "disk_pct": 30, "db_pool_used_pct": 0, "availability": 1},
}
NOISE: dict[str, float] = {
    "error_rate_pct": 0.12, "latency_p95_ms": 0.05, "request_rate_rps": 0.05, "cpu_pct": 2.0,
    "memory_pct": 0.6, "disk_pct": 0.15, "db_pool_used_pct": 3.0, "availability": 0.0,
}
RECOVERY_SECONDS = 30.0


def _rng(*parts: Any) -> Random:
    return Random(zlib.crc32("|".join(str(p) for p in parts).encode()))


def _tick(ts: datetime) -> int:
    return int(ts.timestamp() // TICK_SECONDS)


@dataclass
class ActiveFault:
    spec: ScenarioSpec
    severity: Severity
    onset: datetime
    run_id: str
    cleared_at: datetime | None = None
    cleared_by: str | None = None

    @property
    def intensity(self) -> float:
        return INTENSITY[self.severity]

    def factor(self, ts: datetime) -> float:
        """1 while active, decaying to 0 over RECOVERY_SECONDS after it is cleared."""
        if ts < self.onset:
            return 0.0
        if self.cleared_at is None or ts <= self.cleared_at:
            return 1.0
        return max(0.0, 1.0 - (ts - self.cleared_at).total_seconds() / RECOVERY_SECONDS)


@dataclass
class DeploymentRecord:
    service: str
    version: str
    previous_version: str | None
    deployed_at: datetime
    status: str = "succeeded"
    deployed_by: str = "ci"


@dataclass
class SimulatedEnvironment:
    seed: int = 42
    offset_seconds: float = 0.0
    faults: list[ActiveFault] = field(default_factory=list)
    deployments: list[DeploymentRecord] = field(default_factory=list)
    versions: dict[str, str] = field(default_factory=dict)
    replicas: dict[str, int] = field(default_factory=dict)
    action_log: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        start = utcnow() - timedelta(days=3)
        for svc in ("orders-api", "payment-api", "auth-service", "payment-gateway"):
            self.versions.setdefault(svc, "v2.4.0")
            self.replicas.setdefault(svc, 2)
            self.deployments.append(DeploymentRecord(svc, "v2.4.0", "v2.3.2", start))

    # ------------------------------------------------------------------ clock
    def now(self) -> datetime:
        return utcnow() + timedelta(seconds=self.offset_seconds)

    def advance(self, seconds: float) -> None:
        self.offset_seconds += seconds

    # ------------------------------------------------------------------ faults
    def inject(self, scenario_key: str, severity: Severity, run_id: str) -> ActiveFault:
        spec = get_scenario(scenario_key)
        onset = self.now() - timedelta(seconds=spec.onset_lead_seconds)
        fault = ActiveFault(spec=spec, severity=severity, onset=onset, run_id=run_id)
        self.faults.append(fault)
        if spec.deployment:
            service, version, previous = spec.deployment
            self.deployments.append(
                DeploymentRecord(service, version, previous, onset - timedelta(seconds=60), deployed_by="ci")
            )
            self.versions[service] = version
        return fault

    def housekeeping(self) -> None:
        """Drop fully recovered faults; once none remain, re-align the virtual clock with real time."""
        now = self.now()
        self.faults = [f for f in self.faults
                       if f.cleared_at is None or (now - f.cleared_at).total_seconds() < RECOVERY_SECONDS * 2]
        if not self.faults:
            self.offset_seconds = 0.0

    def active_faults(self, ts: datetime | None = None) -> list[ActiveFault]:
        ts = ts or self.now()
        return [f for f in self.faults if f.factor(ts) > 0]

    def reset(self) -> int:
        """Remove every fault and restore baseline versions/replicas. Returns faults removed."""
        count = len(self.faults)
        self.faults.clear()
        for svc in list(self.versions):
            self.versions[svc] = "v2.4.0"
            self.replicas[svc] = 2
        self.deployments = [d for d in self.deployments if d.version == "v2.4.0"]
        return count

    # ------------------------------------------------------------------ metrics
    def metric_value(self, service: str, metric: str, ts: datetime) -> float:
        base = BASELINES.get(service, {}).get(metric)
        if base is None:
            return 0.0
        rng = _rng(self.seed, service, metric, _tick(ts))
        noise_scale = NOISE[metric] * (base if metric in {"latency_p95_ms", "request_rate_rps"} else 1.0)
        value = base + smooth_noise(rng, noise_scale)
        if metric == "request_rate_rps":
            value += sine_daily(ts.timestamp(), base * 0.08)

        for fault in self.faults:
            factor = fault.factor(ts)
            if factor <= 0:
                continue
            elapsed = (ts - fault.onset).total_seconds()
            effect = fault.spec.effects(elapsed, fault.intensity).get((service, metric))
            if effect is None:
                continue
            op, amount = effect
            if op == "add":
                value += amount * factor
            else:  # set: blend from baseline towards the target
                value = value + (amount - base) * factor
        # Extra replicas relieve CPU and latency pressure.
        extra = self.replicas.get(service, 2) - 2
        if extra > 0 and metric in {"cpu_pct", "latency_p95_ms"}:
            value = base + (value - base) / (1 + extra)

        if metric in PCT_METRICS:
            value = min(100.0, max(0.0, value))
        elif metric == "availability":
            value = 1.0 if value >= 0.5 else 0.0
        else:
            value = max(0.0, value)
        return round(value, 3)

    def snapshot(self, services: list[str] | None = None, ts: datetime | None = None) -> dict[str, dict[str, float]]:
        ts = ts or self.now()
        services = services or list(MONITORED_SERVICES)
        return {s: {m: self.metric_value(s, m, ts) for m in METRICS} for s in services}

    def series(self, service: str, metric: str, start: datetime, end: datetime) -> list[tuple[datetime, float]]:
        first = _tick(start)
        last = _tick(end)
        points = []
        for tick in range(first, last + 1):
            ts = datetime.fromtimestamp(tick * TICK_SECONDS, tz=start.tzinfo)
            points.append((ts, self.metric_value(service, metric, ts)))
        return points

    # ------------------------------------------------------------------ logs
    def logs(self, start: datetime, end: datetime, services: list[str] | None = None) -> list[LogRecord]:
        wanted = set(services or MONITORED_SERVICES)
        records: list[LogRecord] = []
        for tick in range(_tick(start), _tick(end) + 1):
            tick_ts = datetime.fromtimestamp(tick * TICK_SECONDS, tz=start.tzinfo)
            lines = self._baseline_lines(tick)
            for fault in self.faults:
                factor = fault.factor(tick_ts)
                if factor < 0.5:  # a cleared fault stops logging once mostly recovered
                    continue
                elapsed = (tick_ts - fault.onset).total_seconds()
                rng = _rng(self.seed, fault.run_id, "logs", tick)
                lines.extend(fault.spec.logs(elapsed, fault.intensity, rng))
            for i, (service, level, message) in enumerate(lines):
                if service not in wanted:
                    continue
                ts = tick_ts + timedelta(milliseconds=i * 300)
                if start <= ts <= end:
                    records.append(
                        LogRecord(id=f"{service}-{tick}-{i}", ts=ts, service=service, level=level,  # type: ignore[arg-type]
                                  message=message, logger=service.replace("-", "_"))
                    )
        records.sort(key=lambda r: r.ts)
        return records

    def _baseline_lines(self, tick: int) -> list[tuple[str, str, str]]:
        rng = _rng(self.seed, "baseline-logs", tick)
        lines = [
            ("payment-api", "INFO", f"POST /v1/pay 200 in {rng.randint(40, 160)}ms"),
            ("orders-api", "INFO", f"GET /v1/orders 200 in {rng.randint(50, 200)}ms"),
            ("auth-service", "INFO", f"POST /v1/token/validate 200 in {rng.randint(10, 60)}ms"),
            ("payment-gateway", "INFO", f"POST /v1/charges 200 in {rng.randint(150, 400)}ms"),
        ]
        if rng.random() < 0.06:
            lines.append(("payment-api", "WARNING", f"Slow query took {rng.randint(250, 480)}ms: SELECT * FROM payments"))
        if rng.random() < 0.04:
            lines.append(("orders-api", "WARNING", "Retrying cache connection (attempt 1 of 3)"))
        if rng.random() < 0.03:
            lines.append(("auth-service", "WARNING", "Rate limit close to threshold for client web-frontend"))
        return lines

    # ------------------------------------------------------------------ actions
    def apply_action(self, action_id: str, target: str, params: dict[str, Any]) -> dict[str, Any]:
        """Effect of a remediation action on the environment."""
        now = self.now()
        script = params.get("script")
        cleared: list[str] = []
        for fault in self.active_faults(now):
            if fault.cleared_at is None and fault.spec.is_fixed_by(action_id, target, script):
                fault.cleared_at = now
                fault.cleared_by = action_id
                cleared.append(fault.spec.key)

        detail = ""
        if action_id == "rollback_deployment":
            previous = next(
                (d.previous_version for d in reversed(self.deployments) if d.service == target and d.previous_version),
                None,
            )
            if previous is None:
                return {"ok": False, "detail": f"no previous version recorded for {target}"}
            self.deployments.append(DeploymentRecord(target, previous, self.versions.get(target), now,
                                                     status="rolled_back", deployed_by="aiops-sentinel"))
            self.versions[target] = previous
            detail = f"{target} rolled back to {previous}"
        elif action_id == "scale_service":
            replicas = int(params.get("replicas", self.replicas.get(target, 2) + 1))
            self.replicas[target] = replicas
            detail = f"{target} scaled to {replicas} replicas"
        elif action_id == "restart_container":
            detail = f"container {target} restarted"
        elif action_id == "reset_db_pool":
            detail = f"{target} connection pool reset"
        elif action_id == "clear_app_cache":
            detail = f"{target} cache cleared"
        elif action_id == "run_recovery_script":
            detail = f"script {script} completed on {target}"
        else:
            detail = f"{action_id} completed on {target}"

        self.action_log.append({"ts": now.isoformat(), "action": action_id, "target": target,
                                "params": params, "cleared": cleared})
        return {"ok": True, "detail": detail, "cleared_faults": cleared}

    # ------------------------------------------------------------------ diagnostics
    def health(self, service: str) -> dict[str, Any]:
        snap = self.snapshot([service])[service]
        healthy = snap["availability"] >= 1 and snap["error_rate_pct"] < 50
        return {"healthy": healthy, "error_rate_pct": snap["error_rate_pct"],
                "latency_p95_ms": snap["latency_p95_ms"], "version": self.versions.get(service)}

    def db_connectivity(self, service: str) -> dict[str, Any]:
        now = self.now()
        for fault in self.active_faults(now):
            if fault.spec.key == "network_failure" and service == fault.spec.primary_service:
                return {"ok": False, "detail": 'connect to "shop-db":5432 failed: No route to host',
                        "db_server_healthy": True}
        pool = self.metric_value(service, "db_pool_used_pct", now)
        if pool >= 95:
            return {"ok": False, "detail": f"connection checkout timed out; pool {pool:.0f}% in use",
                    "pool_used_pct": pool, "db_server_healthy": True}
        db = self.snapshot(["shop-db"], now)["shop-db"]
        return {"ok": True, "detail": f"SELECT 1 succeeded in {db['latency_p95_ms']:.0f}ms",
                "pool_used_pct": pool, "db_server_healthy": db["availability"] >= 1}

    def recent_deployments(self, since: datetime) -> list[DeploymentRecord]:
        return [d for d in self.deployments if d.deployed_at >= since]
