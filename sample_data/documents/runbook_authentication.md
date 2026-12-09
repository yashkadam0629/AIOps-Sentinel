# Runbook: Authentication service failures

auth-service issues and validates JWTs for all ShopStack services. Signing keys are published in a JWKS document.

## Symptoms

- auth-service error rate high; payment-api and orders-api report `401 Unauthorized` when calling it.
- Logs: `JWT signature verification failed: key id '<kid>' not found in JWKS`.

## Likely causes

- A signing key was rotated but the new key was not published to the JWKS before use.
- Clock skew between services (tokens appear expired or not yet valid).

## Recovery

1. Run the recovery script `rotate_signing_key` on auth-service (high risk, approval required). It republishes the active key set and reloads it.
2. Verify the auth-service error rate is below 2% and downstream 401s stop.

## Prevention

- Publish new keys to the JWKS at least one token lifetime before signing with them.
- Alert on the token validation failure rate, not only on HTTP errors.
