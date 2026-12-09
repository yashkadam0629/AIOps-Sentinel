"""Remediation actions and the human approvals that gate them."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database import Base, TimestampMixin
from backend.models.base import enum_column, uuid_pk
from backend.models.enums import ActionStatus, ActionTier, ApprovalStatus
from backend.models.user import User


class RemediationAction(TimestampMixin, Base):
    __tablename__ = "remediation_actions"
    __table_args__ = (Index("ix_remediation_actions_incident_status", "incident_id", "status"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    action_id: Mapped[str] = mapped_column(String(64), nullable=False)  # registry key, never free text
    tier: Mapped[ActionTier] = mapped_column(enum_column(ActionTier), nullable=False)
    target_service: Mapped[str] = mapped_column(String(80), nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[ActionStatus] = mapped_column(
        enum_column(ActionStatus), nullable=False, default=ActionStatus.PROPOSED
    )
    auto_executed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    verified: Mapped[bool | None] = mapped_column(Boolean)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    approval: Mapped[ApprovalRequest | None] = relationship(back_populates="action", uselist=False)


class ApprovalRequest(TimestampMixin, Base):
    __tablename__ = "approval_requests"
    __table_args__ = (Index("ix_approval_requests_status_requested", "status", "requested_at"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    action_ref: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("remediation_actions.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    required_role: Mapped[str] = mapped_column(String(20), nullable=False, default="approver")
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    risks: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    expected_outcome: Mapped[str] = mapped_column(Text, nullable=False, default="")
    evidence_keys: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[ApprovalStatus] = mapped_column(
        enum_column(ApprovalStatus), nullable=False, default=ApprovalStatus.PENDING
    )
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    comment: Mapped[str | None] = mapped_column(Text)
    graph_thread_id: Mapped[str] = mapped_column(String(64), nullable=False)

    action: Mapped[RemediationAction] = relationship(back_populates="approval")
    decided_by: Mapped[User | None] = relationship()
