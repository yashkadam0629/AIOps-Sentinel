"""Shared fixtures for integration tests: a full workflow stack on the test database."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from backend.database import get_session_factory
from backend.events.event_bus import get_event_bus
from backend.llm.providers.mock import MockLLMProvider
from backend.models import Incident, User
from backend.models.enums import IncidentStatus, UserRole
from backend.orchestration.checkpointer import open_checkpointer
from backend.orchestration.runtime import Runtime, set_runtime
from backend.orchestration.workflow_manager import WorkflowManager, set_workflow_manager
from backend.rag.vector_store import VectorStore, set_vector_store
from backend.security.authentication import hash_password
from backend.services import incident_service as svc
from backend.simulation import incident_simulator
from backend.simulation.incident_simulator import SimulationEngine


@pytest.fixture
async def stack(db_ready: None, tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    engine = SimulationEngine(state_file=tmp_path / "sim.json", seed=21)
    incident_simulator.set_simulation_engine(engine)
    store = VectorStore.in_memory()
    set_vector_store(store)
    for name in ("knowledge", "incident_memory"):
        await store.reset_collection(name)
    set_runtime(Runtime(telemetry_factories={"synthetic": engine.telemetry}, recorder=svc.record_agent_execution,
                        persist=True, verify_settle_seconds=90, vector_store=store, llm=MockLLMProvider()))
    bus = get_event_bus()
    bus.subscribe(svc.persist_event)
    async with get_session_factory()() as session:
        # Close incidents left open by earlier tests so correlation does not merge them.
        for inc in (await session.scalars(select(Incident).where(Incident.status.in_(list(svc.OPEN_STATUSES))))).all():
            inc.status = IncidentStatus.FAILED
        tag = uuid.uuid4().hex[:6]
        user = User(email=f"approver-{tag}@test.local", full_name="Approver",
                    password_hash=hash_password("approver-pass"), role=UserRole.APPROVER)
        viewer = User(email=f"viewer-{tag}@test.local", full_name="Viewer",
                      password_hash=hash_password("viewer-pass"), role=UserRole.VIEWER)
        operator = User(email=f"operator-{tag}@test.local", full_name="Operator",
                        password_hash=hash_password("operator-pass"), role=UserRole.OPERATOR)
        admin = User(email=f"admin-{tag}@test.local", full_name="Admin",
                     password_hash=hash_password("admin-pass"), role=UserRole.ADMIN)
        session.add_all([user, viewer, operator, admin])
        await session.commit()
    async with open_checkpointer(test=True) as saver:
        manager = WorkflowManager(saver)
        set_workflow_manager(manager)
        yield {"engine": engine, "manager": manager, "user": user, "viewer": viewer, "operator": operator,
               "admin": admin, "store": store, "tmp": tmp_path}
        set_workflow_manager(None)
    bus.unsubscribe(svc.persist_event)
