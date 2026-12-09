"""Schema and persistence tests against the real PostgreSQL test database."""

from __future__ import annotations

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Base, Incident, IncidentAlert, IncidentEvent, Service
from backend.models.enums import IncidentStatus, Severity
from backend.utils.helpers import utcnow

pytestmark = pytest.mark.db


async def test_all_tables_exist(session: AsyncSession) -> None:
    rows = await session.execute(
        text("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
    )
    present = {r[0] for r in rows}
    missing = set(Base.metadata.tables) - present
    assert not missing, f"missing tables: {missing}"
    assert len(Base.metadata.tables) == 21


async def test_incident_lifecycle_persists_with_children(session: AsyncSession) -> None:
    service = Service(name="test-svc", display_name="Test", tier=1)
    session.add(service)
    await session.flush()

    incident = Incident(
        code="INC-2099-0001",
        title="Payment API HTTP 500 spike",
        incident_type="HTTP_500_SPIKE",
        severity=Severity.P1,
        detected_at=utcnow(),
        primary_service_id=service.id,
    )
    incident.alerts.append(
        IncidentAlert(service_name="test-svc", rule="error_rate", metric="http_5xx_pct",
                      value=42.5, threshold=5.0, observed_at=utcnow())
    )
    incident.events.append(IncidentEvent(seq=1, event_type="status_changed", summary="detected", ts=utcnow()))
    session.add(incident)
    await session.flush()

    loaded = await session.scalar(select(Incident).where(Incident.code == "INC-2099-0001"))
    assert loaded is not None
    assert loaded.status == IncidentStatus.DETECTED
    assert loaded.severity == Severity.P1
    assert loaded.resolution_seconds is None


async def test_enum_check_constraint_rejects_unknown_severity(session: AsyncSession) -> None:
    with pytest.raises(IntegrityError):
        await session.execute(
            text(
                "INSERT INTO incidents (id, code, title, description, incident_type, severity, status, mode, "
                "priority_score, detected_at) VALUES (gen_random_uuid(), 'INC-X', 't', '', 'X', 'P9', "
                "'detected', 'live', 0, now())"
            )
        )


async def test_incident_code_is_unique(session: AsyncSession) -> None:
    for _ in range(2):
        session.add(Incident(code="INC-2099-0002", title="t", incident_type="X",
                             severity=Severity.P3, detected_at=utcnow()))
    with pytest.raises(IntegrityError):
        await session.flush()
