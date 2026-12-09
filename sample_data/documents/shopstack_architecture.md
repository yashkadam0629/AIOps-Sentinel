# ShopStack architecture overview

ShopStack is the demo e-commerce system monitored by AIOps Sentinel.

## Services

| Service | Tier | Role |
| --- | --- | --- |
| api-gateway | 1 | Routes public traffic |
| orders-api | 1 | Checkout and order management; calls payment-api and shop-db |
| payment-api | 1 | Charges cards; calls auth-service, shop-db and payment-gateway |
| auth-service | 1 | Issues and validates JWTs; uses shop-db and a session cache |
| shop-db | 1 | PostgreSQL for orders, payments and users |
| payment-gateway | 2 | Third-party card processor (mocked locally) |

## Dependency chain

Frontend -> API Gateway -> Orders API -> Payment API -> Database. A failure in payment-api or auth-service surfaces as errors in orders-api and at the gateway; look at the deepest failing service first.

## Service level objectives

- Error rate below 2% (5-minute window).
- p95 latency below 600 ms for internal APIs.
- Payment availability 99.9% monthly.
