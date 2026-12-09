# Demo scenarios

Each scenario injects a real fault, either into the simulator or into the ShopStack containers in live mode. The agents are never told which fault it is. The expected cause is stored in `simulation_runs` and revealed on the incident page only after the investigation ends.

| # | Scenario | What breaks | Evidence the agents should find | Expected diagnosis | Action that fixes it |
| --- | --- | --- | --- | --- | --- |
| 1 | Payment API HTTP 500 spike | A config reload drops a required key | `ConfigError: missing required key`; no recent deployment | Invalid configuration | `run_recovery_script(restore_config)` |
| 2 | DB connection pool exhaustion | payment-api leaks connections | `QueuePool limit ... reached`; pool at 100% while the DB is healthy | Database connection pool exhaustion | `reset_db_pool` (or restart) |
| 3 | High CPU | A runaway job on orders-api | CPU above 90%; "event loop blocked" warnings | CPU overload | `restart_container` or `scale_service` |
| 4 | Memory exhaustion | An unbounded cache in orders-api | Straight-line memory growth (trend detector); `MemoryError` | Memory leak | `restart_container` |
| 5 | Increased API response time | The auth-service session cache is down | payment-api logs `Upstream auth-service responded in ...`; auth-service latency is high | API dependency failure (target: **auth-service**) | `clear_app_cache` on auth-service |
| 6 | Authentication service failure | A signing key is missing from the JWKS | JWT verification errors; 401s from payment-api | Authentication failure | `run_recovery_script(rotate_signing_key)` |
| 7 | Disk space exhaustion | Logs fill the orders-api volume | Disk above 94%; `No space left on device` | Disk space exhaustion | `run_recovery_script(cleanup_disk)` |
| 8 | Network connectivity failure | payment-api can't reach the database host | `No route to host`; pool usage **low**; the DB itself is healthy | Network connectivity problem | `run_recovery_script(reset_network_route)` |
| 9 | Third-party API timeout | The payment gateway stops responding | `ReadTimeout: payment-gateway did not respond`; gateway unavailable | Third-party service failure | `run_recovery_script(enable_payment_fallback)` |
| 10 | Failed deployment | Release v2.4.1 crashes on part of the traffic | A deployment 1 minute before the spike; errors cite `build v2.4.1` | Recent deployment problem | `rollback_deployment` |

Scenarios 1 and 10 look the same from metrics alone: both are an HTTP 500 spike on payment-api. Scenarios 2 and 8 both show database errors. Telling each pair apart needs logs, deployments and diagnostics together, which is what the Root Cause agent does.

## Suggested 10-minute demo

1. **Dashboard.** Show the KPIs, service health and live agent feed.
2. **Simulation Lab.** Trigger *Failed application deployment* at P1. Point out the progress pipeline and the live events.
3. **Investigation page.**
    - Root cause tab: ranked hypotheses with confidence, the evidence for and against each, and the reasoning.
    - Evidence tab: every item cites its source (a PromQL query, log line IDs or a deployment record).
    - Knowledge tab: a similar past incident, labelled "historical context, not proof".
    - Impact tab: the dependency map and the recent deployment.
4. **Approval.** As a *viewer* you can't approve. Sign in as the *approver*: the rollback is high risk, and the card shows its risks and expected outcome. Approve it.
5. **Verification.** Three consecutive healthy samples, then the incident resolves. The banner confirms the diagnosis matched the hidden ground truth.
6. **Reports.** Open the HTML report, download the PDF, and draft a runbook from the incident. Approve it in the Knowledge Base, after which it becomes searchable.
7. **Rejection path.** Trigger *High CPU* and **reject** the restart. The incident escalates, nothing executes, and the report records the rejection.
8. **Resilience.** While an approval is pending, stop the server (`Ctrl+C`) and start it again with `python run.py`. The approval is still there, and approving it resumes the workflow.
9. **Analytics.** Show MTTD, MTTR, diagnosis accuracy, remediation outcomes and LLM token use.

## Live mode

With the full Docker stack running, choose **Live ShopStack** in the Simulation Lab:

- The switch is real: payment-api actually leaks connections, orders-api actually burns CPU, and so on.
- Prometheus scrapes the effect, and the scheduler's monitoring loop detects it, usually within 30–60 seconds.
- Remediation runs against the containers: Docker restarts and admin endpoints.
- Watch the same fault in Grafana (http://localhost:3000, dashboard "ShopStack - Service Health").
- **Reset simulation** clears every chaos switch.
