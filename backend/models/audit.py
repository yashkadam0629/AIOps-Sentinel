"""Audit trail: who did what, to what, with which outcome."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base
from backend.models.base import enum_column, uuid_pk
from backend.models.enums import ActorType


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_ts", "ts"), Index("ix_audit_logs_target", "target"))

    id: Mapped[uuid.UUID] = uuid_pk()
    actor_type: Mapped[ActorType] = mapped_column(enum_column(ActorType), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(120), nullable=False)  # user id / agent name / "scheduler"
    action: Mapped[str] = mapped_column(String(80), nullable=False)  # e.g. remediation.execute
    target: Mapped[str] = mapped_column(String(200), nullable=False)  # e.g. incident:INC-2026-0042
    incident_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    outcome: Mapped[str] = mapped_column(String(40), nullable=False)  # started | succeeded | failed | denied
    detail: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
