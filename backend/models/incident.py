"""Incidents and the records that describe their lifecycle."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database import Base, CreatedAtMixin, TimestampMixin
from backend.models.base import enum_column, uuid_pk
from backend.models.enums import IncidentStatus, RunMode, ServiceImpact, Severity
from backend.models.service import Service


class Incident(TimestampMixin, Base):
    __tablename__ = "incidents"
    __table_args__ = (
        Index("ix_incidents_status_severity", "status", "severity"),
        Index("ix_incidents_detected_at", "detected_at"),
        Index("ix_incidents_correlation_key", "correlation_key"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)  # INC-2026-0042
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    incident_type: Mapped[str] = mapped_column(String(64), nullable=False)  # HTTP_500_SPIKE, ...
    severity: Mapped[Severity] = mapped_column(enum_column(Severity), nullable=False)
    status: Mapped[IncidentStatus] = mapped_column(
        enum_column(IncidentStatus), nullable=False, default=IncidentStatus.DETECTED
    )
    mode: Mapped[RunMode] = mapped_column(enum_column(RunMode), nullable=False, default=RunMode.LIVE)
    priority_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    correlation_key: Mapped[str | None] = mapped_column(String(120))
    primary_service_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("services.id", ondelete="SET NULL")
    )
    graph_thread_id: Mapped[str | None] = mapped_column(String(64))  # LangGraph thread
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    root_cause_summary: Mapped[str | None] = mapped_column(String(300))
    confidence: Mapped[float | None] = mapped_column(Float)

    primary_service: Mapped[Service | None] = relationship()
    services: Mapped[list[IncidentService]] = relationship(
        back_populates="incident", cascade="all, delete-orphan"
    )
    alerts: Mapped[list[IncidentAlert]] = relationship(back_populates="incident", cascade="all, delete-orphan")
    events: Mapped[list[IncidentEvent]] = relationship(
        back_populates="incident", cascade="all, delete-orphan", order_by="IncidentEvent.seq"
    )

    @property
    def resolution_seconds(self) -> float | None:
        if self.resolved_at is None:
            return None
        return (self.resolved_at - self.detected_at).total_seconds()

    def __repr__(self) -> str:
        return f"<Incident {self.code} {self.severity} {self.status}>"


class IncidentService(Base):
    """Many-to-many: which services an incident touches, and how."""

    __tablename__ = "incident_services"

    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("incidents.id", ondelete="CASCADE"), primary_key=True
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("services.id", ondelete="CASCADE"), primary_key=True
    )
    impact: Mapped[ServiceImpact] = mapped_column(
        enum_column(ServiceImpact), nullable=False, default=ServiceImpact.AFFECTED
    )

    incident: Mapped[Incident] = relationship(back_populates="services")
    service: Mapped[Service] = relationship()


class IncidentAlert(CreatedAtMixin, Base):
    """A rule breach observed by the Monitoring agent (several may belong to one incident)."""

    __tablename__ = "incident_alerts"

    id: Mapped[uuid.UUID] = uuid_pk()
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    service_name: Mapped[str] = mapped_column(String(80), nullable=False)
    rule: Mapped[str] = mapped_column(String(80), nullable=False)
    metric: Mapped[str] = mapped_column(String(80), nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    threshold: Mapped[float] = mapped_column(Float, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    incident: Mapped[Incident] = relationship(back_populates="alerts")


class IncidentEvent(Base):
    """Append-only timeline entry; also the source for WebSocket replay."""

    __tablename__ = "incident_events"
    __table_args__ = (
        UniqueConstraint("incident_id", "seq", name="uq_incident_events_seq"),
        Index("ix_incident_events_ts", "ts"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    agent: Mapped[str | None] = mapped_column(String(40))
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)  # agent_started, status_changed, ...
    summary: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    incident: Mapped[Incident] = relationship(back_populates="events")
