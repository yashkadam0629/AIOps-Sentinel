"""Uploaded knowledge documents (their chunks live in ChromaDB)."""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base, TimestampMixin
from backend.models.base import enum_column, uuid_pk
from backend.models.enums import DocumentStatus, DocumentType


class Document(TimestampMixin, Base):
    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = uuid_pk()
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)  # original name, display only
    stored_name: Mapped[str] = mapped_column(String(80), nullable=False)  # random name on disk
    doc_type: Mapped[DocumentType] = mapped_column(
        enum_column(DocumentType), nullable=False, default=DocumentType.OTHER
    )
    mime_type: Mapped[str] = mapped_column(String(80), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[DocumentStatus] = mapped_column(
        enum_column(DocumentStatus), nullable=False, default=DocumentStatus.PROCESSING
    )
    trusted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    error: Mapped[str | None] = mapped_column(Text)
    uploaded_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
