# Runbook: Bad deployments and invalid configuration

Both cause a sudden HTTP 500 spike on one service. Tell them apart before acting.

## Failed deployment

- A deployment of the service happened shortly before the spike (check the deployment log).
- Exceptions reference the new build, e.g. `AttributeError ... (payment/handlers.py:212, build v2.4.1)`.
- Recovery: `rollback_deployment` to the previous version (high risk, approval required). Then open a bug with the stack trace.

## Invalid configuration

- No deployment, but a configuration reload just before the spike (`Configuration reloaded from /etc/payment/payment.yaml`).
- Errors such as `ConfigError: missing required key 'PAYMENT_CURRENCY_MAP'`.
- A rollback will NOT help: the bad configuration is outside the build.
- Recovery: run the recovery script `restore_config` to restore the last known-good configuration.

## Prevention

- Canary releases with automatic rollback when the error rate rises.
- Validate configuration against a schema before reload; keep the previous version for one-step restore.
