"""Monitored services, their dependency graph and deployment history."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database import Base, CreatedAtMixin, TimestampMixin
from backend.models.base import enum_column, uuid_pk
from backend.models.enums import DeploymentStatus


class Service(TimestampMixin, Base):
    __tablename__ = "services"
    __table_args__ = (CheckConstraint("tier BETWEEN 1 AND 3", name="tier_range"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    tier: Mapped[int] = mapped_column(Integer, nullable=False, default=2)  # 1 = business critical
    environment: Mapped[str] = mapped_column(String(32), nullable=False, default="demo")
    health_url: Mapped[str | None] = mapped_column(String(255))
    container_name: Mapped[str | None] = mapped_column(String(120))
    metrics_job: Mapped[str | None] = mapped_column(String(80))  # Prometheus job label

    deployments: Mapped[list[Deployment]] = relationship(back_populates="service", cascade="all, delete-orphan")

    def __repr__(self) -> str:
        return f"<Service {self.name} tier={self.tier}>"


class ServiceDependency(CreatedAtMixin, Base):
    """Directed edge: `upstream` calls / depends on `downstream`."""

    __tablename__ = "service_dependencies"
    __table_args__ = (
        UniqueConstraint("upstream_id", "downstream_id", name="uq_service_dependencies_pair"),
        CheckConstraint("upstream_id <> downstream_id", name="no_self_edge"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    upstream_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("services.id", ondelete="CASCADE"), nullable=False
    )
    downstream_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("services.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="http")  # http | db | external

    upstream: Mapped[Service] = relationship(foreign_keys=[upstream_id])
    downstream: Mapped[Service] = relationship(foreign_keys=[downstream_id])


class Deployment(CreatedAtMixin, Base):
    __tablename__ = "deployments"
    __table_args__ = (Index("ix_deployments_service_time", "service_id", "deployed_at"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("services.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    previous_version: Mapped[str | None] = mapped_column(String(64))
    deployed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deployed_by: Mapped[str] = mapped_column(String(120), nullable=False, default="ci")
    status: Mapped[DeploymentStatus] = mapped_column(
        enum_column(DeploymentStatus), nullable=False, default=DeploymentStatus.SUCCEEDED
    )
    change_summary: Mapped[str] = mapped_column(String(500), nullable=False, default="")

    service: Mapped[Service] = relationship(back_populates="deployments")
