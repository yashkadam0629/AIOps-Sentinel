"""Evidence items: every factual input an agent used, with a pointer to its source."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base, CreatedAtMixin
from backend.models.base import enum_column, uuid_pk
from backend.models.enums import EvidenceKind


class EvidenceItem(CreatedAtMixin, Base):
    __tablename__ = "evidence_items"
    __table_args__ = (UniqueConstraint("incident_id", "evidence_key", name="uq_evidence_items_key"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    evidence_key: Mapped[str] = mapped_column(String(40), nullable=False)  # ev_log_7f3a9c21
    kind: Mapped[EvidenceKind] = mapped_column(enum_column(EvidenceKind), nullable=False)
    produced_by: Mapped[str] = mapped_column(String(40), nullable=False)  # agent name
    source_ref: Mapped[str] = mapped_column(String(500), nullable=False)  # PromQL / log line id / chunk id
    content: Mapped[str] = mapped_column(Text, nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    weight: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
