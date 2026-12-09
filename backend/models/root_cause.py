"""Root-cause analyses; one row per investigation round."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base, CreatedAtMixin
from backend.models.base import uuid_pk


class RootCauseAnalysis(CreatedAtMixin, Base):
    __tablename__ = "root_cause_analyses"

    id: Mapped[uuid.UUID] = uuid_pk()
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    round: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    primary_cause: Mapped[str] = mapped_column(String(120), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    sufficient_evidence: Mapped[bool] = mapped_column(nullable=False, default=False)
    ranked_hypotheses: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    supporting_evidence: Mapped[list[str]] = mapped_column(ARRAY(String(40)), nullable=False, default=list)
    contradicting_evidence: Mapped[list[str]] = mapped_column(ARRAY(String(40)), nullable=False, default=list)
    missing_information: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    recommended_actions: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    investigation_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
