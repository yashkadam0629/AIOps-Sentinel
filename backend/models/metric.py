"""Historical metric samples and predictive risk assessments."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Float, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base, CreatedAtMixin
from backend.models.base import enum_column, uuid_pk
from backend.models.enums import RiskLevel, RunMode


class MetricSample(Base):
    """Down-sampled history used for trends, forecasting and incident replay."""

    __tablename__ = "metric_samples"
    __table_args__ = (
        Index("ix_metric_samples_service_metric_ts", "service_id", "metric", "ts"),
        Index("ix_metric_samples_ts_brin", "ts", postgresql_using="brin"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("services.id", ondelete="CASCADE"), nullable=False
    )
    metric: Mapped[str] = mapped_column(String(64), nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[RunMode] = mapped_column(enum_column(RunMode), nullable=False, default=RunMode.LIVE)


class RiskAssessment(CreatedAtMixin, Base):
    """Output of the Predictive agent. Always an estimate, never a guaranteed failure."""

    __tablename__ = "risk_assessments"
    __table_args__ = (Index("ix_risk_assessments_service_created", "service_id", "created_at"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("services.id", ondelete="CASCADE"), nullable=False
    )
    metric: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_level: Mapped[RiskLevel] = mapped_column(enum_column(RiskLevel), nullable=False)
    eta_low: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    eta_high: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    method: Mapped[str] = mapped_column(String(64), nullable=False)
    recommendation: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
