"""Incident scenarios for the synthetic environment.

A scenario describes a *fault*: how it changes metrics over time, which log lines
it causes, and which recovery actions actually remove it. It never contains
findings. Agents must discover the cause from the generated telemetry.

`expected_cause` and `fixed_by` are ground truth used only to score the agents
afterwards and to decide whether a remediation worked; agents never read them.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from random import Random

from backend.models.enums import Severity

# Effects: (service, metric) -> ("add" | "set", value)
Effect = dict[tuple[str, str], tuple[str, float]]
# Log lines: list of (service, level, message)
LogLines = list[tuple[str, str, str]]

INTENSITY: dict[Severity, float] = {Severity.P1: 1.0, Severity.P2: 0.8, Severity.P3: 0.6, Severity.P4: 0.45}


def ramp(elapsed: float, seconds: float = 120.0) -> float:
    """0 -> 1 over `seconds` after onset."""
    if elapsed <= 0:
        return 0.0
    return min(1.0, elapsed / seconds)


@dataclass(frozen=True)
class ScenarioSpec:
    key: str
    title: str
    description: str
    primary_service: str
    expected_cause: str
    fixed_by: tuple[tuple[str, str, str | None], ...]  # (action_id, target_service, script/None)
    onset_lead_seconds: int  # how long before the trigger the fault began
    effects: Callable[[float, float], Effect]  # (elapsed_s, intensity) -> effects
    logs: Callable[[float, float, Random], LogLines]  # (elapsed_s, intensity, rng) -> lines per 15 s tick
    deployment: tuple[str, str, str] | None = None  # (service, version, previous_version) at onset-60s
    tags: tuple[str, ...] = field(default_factory=tuple)

    def is_fixed_by(self, action_id: str, target: str, script: str | None) -> bool:
        return any(
            action_id == a and target == t and (s is None or s == script) for a, t, s in self.fixed_by
        )


def _n(rng: Random, rate: float) -> int:
    """Poisson-ish count of log lines for one tick."""
    whole = int(rate)
    return whole + (1 if rng.random() < rate - whole else 0)


# --------------------------------------------------------------------------- 1 HTTP 500 spike (bad config)
def _cfg_effects(t: float, k: float) -> Effect:
    r = ramp(t, 60)
    return {
        ("payment-api", "error_rate_pct"): ("add", 40 * k * r),
        ("payment-api", "latency_p95_ms"): ("add", 60 * r),
        ("orders-api", "error_rate_pct"): ("add", 12 * k * r),
    }


def _cfg_logs(t: float, k: float, rng: Random) -> LogLines:
    lines: LogLines = []
    if 0 <= t < 15:
        lines.append(("payment-api", "INFO", "Configuration reloaded from /etc/payment/payment.yaml (sha 7f3a9c)"))
    for _ in range(_n(rng, 3 * k * ramp(t, 60))):
        lines.append(("payment-api", "ERROR",
                      "ConfigError: missing required key 'PAYMENT_CURRENCY_MAP' in /etc/payment/payment.yaml"))
        lines.append(("payment-api", "ERROR",
                      f"POST /v1/pay 500 Internal Server Error in {rng.randint(20, 90)}ms"))
    for _ in range(_n(rng, 1.2 * k * ramp(t, 60))):
        lines.append(("orders-api", "WARNING",
                      f"payment-api returned HTTP 500 for order ord_{rng.randint(10000, 99999)}"))
    return lines


# --------------------------------------------------------------------------- 2 DB pool exhaustion
def _pool_effects(t: float, k: float) -> Effect:
    r = ramp(t, 90)
    return {
        ("payment-api", "db_pool_used_pct"): ("set", 60 + 40 * r),
        ("payment-api", "error_rate_pct"): ("add", 32 * k * r),
        ("payment-api", "latency_p95_ms"): ("add", 1800 * k * r),
        ("orders-api", "error_rate_pct"): ("add", 8 * k * r),
        ("orders-api", "latency_p95_ms"): ("add", 600 * k * r),
    }


def _pool_logs(t: float, k: float, rng: Random) -> LogLines:
    lines: LogLines = []
    r = ramp(t, 90)
    for _ in range(_n(rng, 3 * k * r)):
        lines.append(("payment-api", "ERROR",
                      "sqlalchemy.exc.TimeoutError: QueuePool limit of size 5 overflow 0 reached, "
                      "connection timed out, timeout 30.00"))
    for _ in range(_n(rng, 1.5 * k * r)):
        lines.append(("payment-api", "WARNING",
                      f"Connection checkout from pool waited {rng.uniform(20, 30):.1f}s"))
    for _ in range(_n(rng, 1 * k * r)):
        lines.append(("orders-api", "WARNING",
                      f"payment-api timed out after 5000ms for order ord_{rng.randint(10000, 99999)}"))
    return lines


# --------------------------------------------------------------------------- 3 High CPU
def _cpu_effects(t: float, k: float) -> Effect:
    r = ramp(t, 60)
    return {
        ("orders-api", "cpu_pct"): ("set", 35 + 61 * r),
        ("orders-api", "latency_p95_ms"): ("add", 1100 * k * r),
        ("orders-api", "error_rate_pct"): ("add", 5 * k * r),
    }


def _cpu_logs(t: float, k: float, rng: Random) -> LogLines:
    lines: LogLines = []
    r = ramp(t, 60)
    for _ in range(_n(rng, 2 * k * r)):
        lines.append(("orders-api", "WARNING",
                      f"Worker heartbeat delayed {rng.uniform(1.5, 3.5):.1f}s - event loop blocked"))
    for _ in range(_n(rng, 1 * k * r)):
        lines.append(("orders-api", "ERROR", "Request timeout after 5000ms on GET /v1/orders"))
    if r > 0.5 and rng.random() < 0.3:
        lines.append(("orders-api", "WARNING", "Recommendation refresh job still running after 240s"))
    return lines


# --------------------------------------------------------------------------- 4 Memory leak
def _mem_level(t: float, k: float) -> float:
    return min(97.0, 42 + 0.06 * max(k, 0.9) * max(t, 0) + 6 * ramp(t, 900))


def _mem_effects(t: float, k: float) -> Effect:
    mem = _mem_level(t, k)
    eff: Effect = {("orders-api", "memory_pct"): ("set", mem)}
    if mem > 88:
        pressure = (mem - 88) / 9
        eff[("orders-api", "error_rate_pct")] = ("add", 9 * pressure)
        eff[("orders-api", "latency_p95_ms")] = ("add", 700 * pressure)
    return eff


def _mem_logs(t: float, k: float, rng: Random) -> LogLines:
    mem = _mem_level(t, k)
    lines: LogLines = []
    if mem > 75 and rng.random() < 0.6:
        lines.append(("orders-api", "WARNING", f"GC pause {rng.randint(400, 1200)}ms, heap usage {mem:.0f}%"))
    if mem > 88:
        for _ in range(_n(rng, 2 * (mem - 88) / 9 + 0.3)):
            lines.append(("orders-api", "ERROR", "MemoryError: unable to allocate buffer for response cache"))
    return lines


# --------------------------------------------------------------------------- 5 Slow dependency
def _slow_effects(t: float, k: float) -> Effect:
    r = ramp(t, 90)
    return {
        ("auth-service", "latency_p95_ms"): ("add", 1700 * k * r),
        ("payment-api", "latency_p95_ms"): ("add", 1900 * k * r),
        ("payment-api", "error_rate_pct"): ("add", 4 * k * r),
        ("orders-api", "latency_p95_ms"): ("add", 1100 * k * r),
    }


def _slow_logs(t: float, k: float, rng: Random) -> LogLines:
    lines: LogLines = []
    r = ramp(t, 90)
    for _ in range(_n(rng, 3 * k * r)):
        lines.append(("payment-api", "WARNING",
                      f"Upstream auth-service responded in {rng.randint(1500, 2600)} ms (budget 1000 ms)"))
    for _ in range(_n(rng, 1.5 * k * r)):
        lines.append(("auth-service", "WARNING",
                      f"Session cache unavailable, falling back to database lookup ({rng.randint(900, 1900)} ms)"))
    return lines


# --------------------------------------------------------------------------- 6 Auth failure
def _auth_effects(t: float, k: float) -> Effect:
    r = ramp(t, 45)
    return {
        ("auth-service", "error_rate_pct"): ("add", 55 * k * r),
        ("payment-api", "error_rate_pct"): ("add", 25 * k * r),
        ("orders-api", "error_rate_pct"): ("add", 14 * k * r),
    }


def _auth_logs(t: float, k: float, rng: Random) -> LogLines:
    lines: LogLines = []
    r = ramp(t, 45)
    for _ in range(_n(rng, 3 * k * r)):
        lines.append(("auth-service", "ERROR",
                      "JWT signature verification failed: key id 'k-2026-11' not found in JWKS"))
    for _ in range(_n(rng, 2 * k * r)):
        lines.append(("payment-api", "ERROR", "auth-service rejected service token: 401 Unauthorized"))
    return lines


# --------------------------------------------------------------------------- 7 Disk exhaustion
def _disk_level(t: float, k: float) -> float:
    return min(99.5, 61 + 38 * ramp(t, 600) * max(k, 0.9))


def _disk_effects(t: float, k: float) -> Effect:
    disk = _disk_level(t, k)
    eff: Effect = {("orders-api", "disk_pct"): ("set", disk)}
    if disk > 95:
        eff[("orders-api", "error_rate_pct")] = ("add", 14 * (disk - 95) / 4.5)
    return eff


def _disk_logs(t: float, k: float, rng: Random) -> LogLines:
    disk = _disk_level(t, k)
    lines: LogLines = []
    if disk > 85 and rng.random() < 0.5:
        lines.append(("orders-api", "WARNING", f"Disk usage at {disk:.0f}% on /var"))
    if disk > 95:
        for _ in range(_n(rng, 2)):
            lines.append(("orders-api", "ERROR",
                          "OSError: [Errno 28] No space left on device: '/var/log/orders/app.log'"))
    return lines


# --------------------------------------------------------------------------- 8 Network failure (app <-> db)
def _net_effects(t: float, k: float) -> Effect:
    r = ramp(t, 30)
    return {
        ("payment-api", "error_rate_pct"): ("add", 45 * k * r),
        ("payment-api", "latency_p95_ms"): ("add", 2500 * k * r),
        ("payment-api", "db_pool_used_pct"): ("set", 8.0),
        ("orders-api", "error_rate_pct"): ("add", 12 * k * r),
    }


def _net_logs(t: float, k: float, rng: Random) -> LogLines:
    lines: LogLines = []
    r = ramp(t, 30)
    for _ in range(_n(rng, 3 * k * r)):
        lines.append(("payment-api", "ERROR",
                      'psycopg.OperationalError: connection to server at "shop-db" (10.0.3.5), port 5432 '
                      "failed: No route to host"))
    return lines


# --------------------------------------------------------------------------- 9 Third-party timeout
def _tp_effects(t: float, k: float) -> Effect:
    r = ramp(t, 45)
    return {
        ("payment-gateway", "availability"): ("set", 0.0 if r > 0.3 else 1.0),
        ("payment-gateway", "latency_p95_ms"): ("add", 8000 * r),
        ("payment-api", "error_rate_pct"): ("add", 30 * k * r),
        ("payment-api", "latency_p95_ms"): ("add", 5000 * r),
    }


def _tp_logs(t: float, k: float, rng: Random) -> LogLines:
    lines: LogLines = []
    for _ in range(_n(rng, 3 * k * ramp(t, 45))):
        lines.append(("payment-api", "ERROR",
                      "httpx.ReadTimeout: payment-gateway did not respond within 5.0s (POST /v1/charges)"))
    return lines


# --------------------------------------------------------------------------- 10 Failed deployment
def _deploy_effects(t: float, k: float) -> Effect:
    r = ramp(t, 60)
    return {
        ("payment-api", "error_rate_pct"): ("add", 35 * k * r),
        ("payment-api", "latency_p95_ms"): ("add", 120 * r),
        ("orders-api", "error_rate_pct"): ("add", 10 * k * r),
    }


def _deploy_logs(t: float, k: float, rng: Random) -> LogLines:
    lines: LogLines = []
    if 0 <= t < 15:
        lines.append(("payment-api", "INFO", "Starting payment-api version v2.4.1 (build 1187)"))
    for _ in range(_n(rng, 3 * k * ramp(t, 60))):
        lines.append(("payment-api", "ERROR",
                      "AttributeError: 'NoneType' object has no attribute 'card_token' "
                      "(payment/handlers.py:212, build v2.4.1)"))
    return lines


SCENARIOS: dict[str, ScenarioSpec] = {
    s.key: s
    for s in (
        ScenarioSpec(
            "payment_http_500", "Payment API HTTP 500 spike",
            "Payment API starts returning HTTP 500 errors to a large share of requests.",
            "payment-api", "invalid_configuration",
            (("run_recovery_script", "payment-api", "restore_config"),), 180, _cfg_effects, _cfg_logs,
        ),
        ScenarioSpec(
            "db_pool_exhaustion", "Database connection pool exhaustion",
            "Payment API holds database connections without releasing them.",
            "payment-api", "db_connection_exhaustion",
            (("reset_db_pool", "payment-api", None), ("restart_container", "payment-api", None)),
            240, _pool_effects, _pool_logs,
        ),
        ScenarioSpec(
            "high_cpu", "High CPU utilisation",
            "A runaway background job saturates the Orders API CPU.",
            "orders-api", "cpu_overload",
            (("restart_container", "orders-api", None), ("scale_service", "orders-api", None)),
            180, _cpu_effects, _cpu_logs,
        ),
        ScenarioSpec(
            "memory_exhaustion", "Memory exhaustion",
            "The Orders API response cache grows without bound.",
            "orders-api", "memory_leak",
            (("restart_container", "orders-api", None),), 900, _mem_effects, _mem_logs,
        ),
        ScenarioSpec(
            "slow_api", "Increased API response time",
            "Payment latency rises because a dependency answers slowly.",
            "payment-api", "api_dependency_failure",
            (("clear_app_cache", "auth-service", None), ("restart_container", "auth-service", None)),
            240, _slow_effects, _slow_logs,
        ),
        ScenarioSpec(
            "auth_failure", "Authentication service failure",
            "Token validation fails across services.",
            "auth-service", "authentication_failure",
            (("run_recovery_script", "auth-service", "rotate_signing_key"),), 150, _auth_effects, _auth_logs,
        ),
        ScenarioSpec(
            "disk_exhaustion", "Disk space exhaustion",
            "Log volume on the Orders API host fills up.",
            "orders-api", "disk_exhaustion",
            (("run_recovery_script", "orders-api", "cleanup_disk"),), 660, _disk_effects, _disk_logs,
        ),
        ScenarioSpec(
            "network_failure", "Network connectivity failure",
            "Payment API can no longer reach the database host.",
            "payment-api", "network_connectivity",
            (("run_recovery_script", "payment-api", "reset_network_route"),), 150, _net_effects, _net_logs,
        ),
        ScenarioSpec(
            "third_party_timeout", "Third-party API timeout",
            "The external payment gateway stops responding.",
            "payment-api", "third_party_failure",
            (("run_recovery_script", "payment-api", "enable_payment_fallback"),), 180, _tp_effects, _tp_logs,
        ),
        ScenarioSpec(
            "failed_deployment", "Failed application deployment",
            "A new Payment API release crashes on part of the traffic.",
            "payment-api", "deployment_regression",
            (("rollback_deployment", "payment-api", None),), 180, _deploy_effects, _deploy_logs,
            deployment=("payment-api", "v2.4.1", "v2.4.0"),
        ),
    )
}


def get_scenario(key: str) -> ScenarioSpec:
    try:
        return SCENARIOS[key]
    except KeyError as exc:
        raise KeyError(f"unknown scenario {key!r}; choose one of {sorted(SCENARIOS)}") from exc


def smooth_noise(rng: Random, scale: float) -> float:
    """Gaussian noise with light tails, used for baseline jitter."""
    return max(-3.0, min(3.0, rng.gauss(0, 1))) * scale


def sine_daily(ts_seconds: float, amplitude: float) -> float:
    """Slow traffic wave so baselines are not perfectly flat."""
    return amplitude * math.sin(2 * math.pi * (ts_seconds % 3600) / 3600)
