# Runbook: Slow dependencies, third-party timeouts and network failures

## Slow internal dependency

Symptoms: a caller's latency rises while its own CPU and memory are normal. Logs on the caller say `Upstream <service> responded in <ms> ms (budget 1000 ms)`.

Recovery: fix the dependency, not the caller. For auth-service cache failures ("Session cache unavailable, falling back to database lookup") run `clear_app_cache` on auth-service to re-establish the cache connection; restart it if that does not help.

## Third-party payment gateway timeout

Symptoms: payment-api logs `httpx.ReadTimeout: payment-gateway did not respond within 5.0s`; payment-gateway availability drops; internal services are healthy.

Recovery: we cannot fix the provider. Run the recovery script `enable_payment_fallback` on payment-api to route charges to the secondary provider. Notify the provider and watch their status page.

## Network failure between application and database

Symptoms: `psycopg.OperationalError: connection to server at "shop-db" ... failed: No route to host`. The database itself is healthy and other services can reach it. Pool usage is LOW, because connections fail immediately. That is how to tell this from pool exhaustion.

Recovery: run the recovery script `reset_network_route` on the affected service to re-apply the service's network route and DNS configuration. Restarting the database does not help.
