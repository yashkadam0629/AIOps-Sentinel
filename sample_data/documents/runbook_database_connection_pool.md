# Runbook: Database connection pool exhaustion

Applies to: payment-api, orders-api, auth-service (SQLAlchemy QueuePool, size 5, overflow 0).

## Symptoms

- HTTP 500 rate rises on the service; p95 latency climbs towards the 30 s checkout timeout.
- Logs show `sqlalchemy.exc.TimeoutError: QueuePool limit of size 5 overflow 0 reached`.
- `db_pool_used_pct` sits at or near 100% while the database itself (shop-db) is healthy.

## How to confirm

1. Check pool usage for the service in Grafana (panel "DB pool in use").
2. Run the `check_db_connectivity` diagnostic: a checkout timeout with the server healthy confirms the pool, not the database, is the bottleneck.
3. Look for a recent change that opens sessions without closing them (missing `finally`, background tasks holding sessions).

## Recovery

1. `reset_db_pool` on the affected service (low risk): closes leaked connections and recreates the pool.
2. If errors return within minutes, `restart_container` (high risk, needs approval).
3. Verify: pool usage below 80% and error rate below 2% for three consecutive samples.

## Do not

- Do not raise the pool size as a first response; it hides the leak and can exhaust `max_connections` on shop-db.
- Do not restart shop-db: the database is not the problem.

## Prevention

- Use session context managers everywhere; add a lint rule for bare `Session()` calls.
- Alert when pool usage stays above 80% for five minutes.
