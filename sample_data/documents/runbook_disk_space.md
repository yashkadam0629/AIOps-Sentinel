# Runbook: Disk space exhaustion

## Symptoms

- `disk_pct` climbs over minutes to hours; warnings `Disk usage at 9x% on /var`.
- At 100%: `OSError: [Errno 28] No space left on device` and requests that write logs or temp files fail.

## Recovery

1. Run the recovery script `cleanup_disk` on the service (high risk, approval required). It removes rotated logs older than 24 hours and temporary upload files.
2. Verify disk usage below 85% and that errors stop.

## Prevention

- Log rotation with size caps (for example 100 MB x 5 files).
- Alert at 80% disk usage, not 95%.
