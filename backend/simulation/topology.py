"""The ShopStack service catalogue and dependency graph.

Single source of truth used by the seed script, the simulator and the agents
(dependency mapping, correlation, blast-radius analysis).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ServiceInfo:
    name: str
    display_name: str
    tier: int
    description: str
    health_url: str | None = None
    container_name: str | None = None
    metrics_job: str | None = None
    monitored: bool = True  # has its own metrics


SERVICES: tuple[ServiceInfo, ...] = (
    ServiceInfo("frontend", "Web Frontend", 2, "Customer-facing storefront", monitored=False),
    ServiceInfo("api-gateway", "API Gateway", 1, "Routes public traffic to backend services", monitored=False),
    ServiceInfo("orders-api", "Orders API", 1, "Cart checkout and order management",
                "http://localhost:8102/health", "shopstack-orders-api", "orders-api"),
    ServiceInfo("payment-api", "Payment API", 1, "Charges cards through the payment gateway",
                "http://localhost:8101/health", "shopstack-payment-api", "payment-api"),
    ServiceInfo("auth-service", "Authentication Service", 1, "Issues and validates session tokens",
                "http://localhost:8103/health", "shopstack-auth-service", "auth-service"),
    ServiceInfo("shop-db", "Shop Database", 1, "PostgreSQL database for orders, payments and users",
                None, "shopstack-db", "shop-db"),
    ServiceInfo("payment-gateway", "Payment Gateway (third party)", 2, "External card processor (mocked locally)",
                "http://localhost:8104/health", "shopstack-payment-gateway", "payment-gateway"),
)

# (upstream, downstream, kind): upstream depends on downstream
DEPENDENCIES: tuple[tuple[str, str, str], ...] = (
    ("frontend", "api-gateway", "http"),
    ("api-gateway", "orders-api", "http"),
    ("api-gateway", "auth-service", "http"),
    ("orders-api", "payment-api", "http"),
    ("orders-api", "shop-db", "db"),
    ("payment-api", "auth-service", "http"),
    ("payment-api", "shop-db", "db"),
    ("payment-api", "payment-gateway", "external"),
    ("auth-service", "shop-db", "db"),
)

MONITORED_SERVICES: tuple[str, ...] = tuple(s.name for s in SERVICES if s.monitored)


@dataclass
class Topology:
    services: dict[str, ServiceInfo] = field(default_factory=lambda: {s.name: s for s in SERVICES})
    edges: list[tuple[str, str, str]] = field(default_factory=lambda: list(DEPENDENCIES))

    def tier(self, service: str) -> int:
        info = self.services.get(service)
        return info.tier if info else 3

    def dependencies_of(self, service: str) -> list[str]:
        """Services `service` calls directly."""
        return [down for up, down, _ in self.edges if up == service]

    def dependents_of(self, service: str) -> list[str]:
        """Services that call `service` directly."""
        return [up for up, down, _ in self.edges if down == service]

    def blast_radius(self, service: str) -> list[str]:
        """Every service that (transitively) depends on `service`."""
        seen: set[str] = set()
        queue = deque([service])
        while queue:
            current = queue.popleft()
            for parent in self.dependents_of(current):
                if parent not in seen:
                    seen.add(parent)
                    queue.append(parent)
        return sorted(seen)

    def connected(self, a: str, b: str) -> bool:
        """True when one service is reachable from the other along dependency edges."""
        return b in self.blast_radius(a) or a in self.blast_radius(b) or a == b

    def as_graph(self) -> dict[str, list[dict[str, str]]]:
        return {
            "nodes": [{"id": s.name, "label": s.display_name, "tier": str(s.tier)} for s in self.services.values()],
            "edges": [{"from": u, "to": d, "kind": k} for u, d, k in self.edges],
        }


DEFAULT_TOPOLOGY = Topology()
