"""Simulation runs. `expected_cause` is ground truth that agents never read;
it is compared with the agents' conclusion afterwards to measure accuracy."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base, CreatedAtMixin
from backend.models.base import enum_column, uuid_pk
from backend.models.enums import RunMode, Severity


class SimulationRun(CreatedAtMixin, Base):
    __tablename__ = "simulation_runs"

    id: Mapped[uuid.UUID] = uuid_pk()
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("incidents.id", ondelete="SET NULL"), index=True
    )
    scenario: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    severity: Mapped[Severity] = mapped_column(enum_column(Severity), nullable=False)
    mode: Mapped[RunMode] = mapped_column(enum_column(RunMode), nullable=False)
    seed: Mapped[int | None] = mapped_column()
    expected_cause: Mapped[str] = mapped_column(String(120), nullable=False)
    expected_actions: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    diagnosed_cause: Mapped[str | None] = mapped_column(String(120))
    diagnosed_confidence: Mapped[float | None] = mapped_column(Float)
    matched: Mapped[bool | None] = mapped_column(Boolean)
    fault_params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reset_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
