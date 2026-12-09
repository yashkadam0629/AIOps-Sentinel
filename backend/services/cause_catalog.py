"""Root-cause hypotheses and their evidence signatures.

Each cause lists the evidence *signals* that support it and the ones that argue
against it, with weights. The Root Cause agent scores hypotheses with these
signatures, a transparent and testable model. The LLM only writes the narrative.

Signals come from:
* Monitoring: error_rate_high, latency_high, cpu_high, memory_high, disk_high,
  pool_saturated, pool_normal, unavailable, db_healthy, dependency_latency_high
* Anomaly detection: memory_rising, disk_rising, traffic_drop
* Log analysis: db_pool_timeout, db_unreachable, auth_failure, upstream_slow,
  third_party_timeout, out_of_memory, disk_full, config_error, code_exception,
  cpu_starvation, cache_failure, timeout
* Deployments: recent_deployment, no_recent_deployment, deploy_version_in_errors
* Diagnostics: db_connectivity_ok, db_unreachable, pool_saturated, db_down
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CauseDefinition:
    id: str
    label: str
    supports: dict[str, float]
    contradicts: dict[str, float] = field(default_factory=dict)
    # (action_id, target_hint, params). target_hint: "target" = resolved target service,
    # or a literal service name.
    remediations: tuple[tuple[str, str, dict[str, object]], ...] = ()
    diagnostics: tuple[str, ...] = ("health_check",)
    preventive: tuple[str, ...] = ()


GENERIC_SIGNALS = {"error_rate_high", "latency_high", "timeout", "http_5xx", "unavailable"}
# Readings of normal state: they can support a cause but never establish it on their own.
CONTEXT_SIGNALS = {"db_healthy", "pool_normal", "no_recent_deployment", "db_connectivity_ok"}
NON_SPECIFIC_SIGNALS = GENERIC_SIGNALS | CONTEXT_SIGNALS

CAUSES: dict[str, CauseDefinition] = {
    c.id: c
    for c in (
        CauseDefinition(
            "db_connection_exhaustion", "Database connection pool exhaustion",
            supports={"db_pool_timeout": 1.6, "pool_saturated": 1.2, "error_rate_high": 0.3, "latency_high": 0.3},
            contradicts={"pool_normal": 1.0, "db_unreachable": 0.8, "db_connectivity_ok": 0.6},
            remediations=(("reset_db_pool", "target", {}), ("restart_container", "target", {})),
            diagnostics=("check_db_connectivity", "health_check"),
            preventive=("Release connections in a finally block or context manager",
                        "Alert when pool usage stays above 80% for 5 minutes",
                        "Size the pool against peak concurrency and set a checkout timeout"),
        ),
        CauseDefinition(
            "memory_leak", "Memory leak",
            supports={"memory_rising": 1.6, "out_of_memory": 1.3, "memory_high": 1.0, "latency_high": 0.2},
            remediations=(("restart_container", "target", {}),),
            diagnostics=("query_metrics_snapshot",),
            preventive=("Bound in-process caches (LRU with a max size)",
                        "Add a memory growth alert on the 1-hour slope",
                        "Profile heap allocations in staging under load"),
        ),
        CauseDefinition(
            "cpu_overload", "CPU overload",
            supports={"cpu_high": 1.6, "cpu_starvation": 1.1, "latency_high": 0.3},
            contradicts={"upstream_slow": 0.6},
            remediations=(("restart_container", "target", {}), ("scale_service", "target", {"replicas": 3})),
            diagnostics=("query_metrics_snapshot",),
            preventive=("Move long-running jobs off the request-serving workers",
                        "Configure autoscaling on CPU above 70%"),
        ),
        CauseDefinition(
            "api_dependency_failure", "API dependency failure",
            supports={"upstream_slow": 1.6, "dependency_latency_high": 1.1, "cache_failure": 0.5, "latency_high": 0.3},
            contradicts={"cpu_high": 0.6},
            remediations=(("clear_app_cache", "target", {}), ("restart_container", "target", {})),
            diagnostics=("health_check",),
            preventive=("Set per-dependency timeouts and circuit breakers",
                        "Monitor the dependency's latency SLO directly"),
        ),
        CauseDefinition(
            "invalid_configuration", "Invalid configuration",
            supports={"config_error": 2.0, "error_rate_high": 0.3},
            contradicts={"recent_deployment": 0.4},
            remediations=(("run_recovery_script", "target", {"script": "restore_config"}),),
            diagnostics=("health_check",),
            preventive=("Validate configuration against a schema before reload",
                        "Keep the last known-good configuration for one-step restore"),
        ),
        CauseDefinition(
            "network_connectivity", "Network connectivity problem",
            supports={"db_unreachable": 1.6, "db_healthy": 0.5, "pool_normal": 0.5, "error_rate_high": 0.3},
            contradicts={"pool_saturated": 0.8, "db_connectivity_ok": 1.0, "db_down": 0.8},
            remediations=(("run_recovery_script", "target", {"script": "reset_network_route"}),),
            diagnostics=("check_db_connectivity", "health_check"),
            preventive=("Add network path monitoring between application and database subnets",
                        "Alert on connection errors separately from pool saturation"),
        ),
        CauseDefinition(
            "database_down", "Database downtime",
            supports={"db_down": 1.8, "db_unreachable": 0.8, "error_rate_high": 0.3},
            contradicts={"db_healthy": 1.4, "db_connectivity_ok": 1.0},
            remediations=(("restart_container", "shop-db", {}),),
            diagnostics=("check_db_connectivity",),
            preventive=("Run the database with a replica and automated failover",),
        ),
        CauseDefinition(
            "authentication_failure", "Authentication failure",
            supports={"auth_failure": 2.0, "error_rate_high": 0.3},
            remediations=(("run_recovery_script", "target", {"script": "rotate_signing_key"}),),
            diagnostics=("health_check",),
            preventive=("Publish new signing keys to the JWKS before switching to them",
                        "Alert on token validation failure rate"),
        ),
        CauseDefinition(
            "deployment_regression", "Recent deployment problem",
            supports={"deploy_version_in_errors": 1.6, "recent_deployment": 1.0, "code_exception": 0.6,
                      "error_rate_high": 0.3},
            contradicts={"no_recent_deployment": 1.2, "config_error": 0.6},
            remediations=(("rollback_deployment", "target", {}),),
            diagnostics=("health_check",),
            preventive=("Use canary releases with automatic rollback on error-rate increase",
                        "Add a contract test for the failing code path"),
        ),
        CauseDefinition(
            "third_party_failure", "Third-party service failure",
            supports={"third_party_timeout": 2.0, "latency_high": 0.3, "error_rate_high": 0.2},
            remediations=(("run_recovery_script", "target", {"script": "enable_payment_fallback"}),),
            diagnostics=("health_check",),
            preventive=("Keep a secondary payment provider behind a circuit breaker",
                        "Track the provider's status page and latency"),
        ),
        CauseDefinition(
            "disk_exhaustion", "Disk space exhaustion",
            supports={"disk_full": 1.6, "disk_high": 1.2, "disk_rising": 0.8},
            remediations=(("run_recovery_script", "target", {"script": "cleanup_disk"}),),
            diagnostics=("query_metrics_snapshot",),
            preventive=("Enable log rotation with size caps", "Alert at 80% disk usage"),
        ),
    )
}


def cause_label(cause_id: str) -> str:
    cause = CAUSES.get(cause_id)
    return cause.label if cause else cause_id
