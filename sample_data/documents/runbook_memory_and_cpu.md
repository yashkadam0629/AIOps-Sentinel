# Runbook: Memory leaks and CPU saturation

## Memory leak

### Symptoms

- `memory_pct` rises steadily for tens of minutes (straight-line growth), then GC pauses and `MemoryError` appear.
- Latency and errors increase only once memory is above roughly 88%.

### Recovery

1. Capture a heap profile if possible (py-spy dump or tracemalloc snapshot) for the post-incident review.
2. `restart_container` on the service (high risk, approval required). Memory returns to baseline immediately.
3. Expect recurrence: the restart buys time until the leak is fixed. Schedule the fix.

### Common causes

- Unbounded in-process caches (response cache, memoised lookups without a size limit).
- Event listeners or closures retained per request.

## CPU saturation

### Symptoms

- `cpu_pct` above 90% on one service, worker heartbeat warnings ("event loop blocked"), request timeouts.
- Dependencies are healthy and the database is idle.

### Recovery

1. Identify the runaway work (scheduled job, retry storm, expensive endpoint).
2. `restart_container` stops a runaway job; `scale_service` (within policy limits) spreads legitimate load.
3. Verify CPU below 75% and p95 latency below 600 ms.

### Prevention

- Move batch jobs (recommendation refresh, reports) to a separate worker.
- Enable CPU-based autoscaling with sane maximums.
