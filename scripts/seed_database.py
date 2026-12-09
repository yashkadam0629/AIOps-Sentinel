"""Seed reference data: demo users, the ShopStack services, their dependency graph
and a baseline deployment per service.

Idempotent: running it twice changes nothing. Users are created only when their
password is set in .env (SEED_ADMIN_PASSWORD, ...), so no password is hard-coded.

    python scripts/seed_database.py
    python scripts/seed_database.py --test   # seed the test database
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from backend.config import get_settings  # noqa: E402
from backend.database import dispose_engine, get_session_factory, init_engine  # noqa: E402
from backend.models import Deployment, Service, ServiceDependency, User  # noqa: E402
from backend.models.enums import DeploymentStatus, UserRole  # noqa: E402
from backend.security.authentication import hash_password  # noqa: E402
from backend.simulation.topology import DEPENDENCIES as TOPOLOGY_DEPENDENCIES  # noqa: E402
from backend.simulation.topology import SERVICES as TOPOLOGY_SERVICES  # noqa: E402
from backend.utils.helpers import utcnow  # noqa: E402
from backend.utils.logger import get_logger, setup_logging  # noqa: E402

logger = get_logger("seed")

SERVICES = [
    (i.name, i.display_name, i.tier, i.description, i.health_url, i.container_name, i.metrics_job)
    for i in TOPOLOGY_SERVICES
]
DEPENDENCIES = list(TOPOLOGY_DEPENDENCIES)

USERS: list[tuple[str, str, UserRole, str]] = [
    ("admin@aiops.local", "Platform Admin", UserRole.ADMIN, "seed_admin_password"),
    ("approver@aiops.local", "On-call Lead", UserRole.APPROVER, "seed_approver_password"),
    ("operator@aiops.local", "SRE Operator", UserRole.OPERATOR, "seed_operator_password"),
    ("viewer@aiops.local", "Read-only Viewer", UserRole.VIEWER, "seed_viewer_password"),
]


async def seed_services(session: AsyncSession) -> dict[str, Service]:
    existing = {s.name: s for s in (await session.scalars(select(Service))).all()}
    for name, display, tier, desc, health, container, job in SERVICES:
        service = existing.get(name)
        if service is None:
            service = Service(name=name)
            session.add(service)
            existing[name] = service
            logger.info("service + %s", name)
        service.display_name = display
        service.tier = tier
        service.description = desc
        service.health_url = health
        service.container_name = container
        service.metrics_job = job
        service.environment = "demo"
    await session.flush()
    return existing


async def seed_dependencies(session: AsyncSession, services: dict[str, Service]) -> None:
    rows = (await session.scalars(select(ServiceDependency))).all()
    present = {(d.upstream_id, d.downstream_id) for d in rows}
    for up, down, kind in DEPENDENCIES:
        key = (services[up].id, services[down].id)
        if key not in present:
            session.add(ServiceDependency(upstream_id=key[0], downstream_id=key[1], kind=kind))
            logger.info("dependency + %s -> %s", up, down)


async def seed_deployments(session: AsyncSession, services: dict[str, Service]) -> None:
    for name in ("orders-api", "payment-api", "auth-service", "payment-gateway"):
        service = services[name]
        has_any = await session.scalar(select(Deployment.id).where(Deployment.service_id == service.id).limit(1))
        if has_any is None:
            session.add(
                Deployment(
                    service_id=service.id,
                    version="v2.4.0",
                    previous_version="v2.3.2",
                    deployed_at=utcnow() - timedelta(days=3),
                    deployed_by="ci",
                    status=DeploymentStatus.SUCCEEDED,
                    change_summary="Baseline release",
                )
            )
            logger.info("deployment + %s v2.4.0", name)


async def seed_users(session: AsyncSession) -> int:
    settings = get_settings()
    created = 0
    for email, full_name, role, setting_name in USERS:
        password = getattr(settings, setting_name).get_secret_value()
        if not password:
            logger.info("user   skip %s (%s not set)", email, setting_name.upper())
            continue
        if await session.scalar(select(User.id).where(User.email == email)) is not None:
            continue
        session.add(User(email=email, full_name=full_name, role=role, password_hash=hash_password(password)))
        created += 1
        logger.info("user   + %s (%s)", email, role.value)
    return created


async def main(test: bool) -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    init_engine(settings, test=test)
    try:
        async with get_session_factory()() as session:
            services = await seed_services(session)
            await seed_dependencies(session, services)
            await seed_deployments(session, services)
            await seed_users(session)
            await session.commit()
        logger.info("Seed complete (%s database)", "test" if test else "main")
    finally:
        await dispose_engine()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--test", action="store_true", help="seed the test database instead")
    args = parser.parse_args()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]
    asyncio.run(main(args.test))
