"""Column helpers shared by all model modules."""

from __future__ import annotations

import uuid
from enum import Enum
from typing import Any

from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column


def enum_column(enum_cls: type[Enum], **kwargs: Any) -> SAEnum:
    """VARCHAR + CHECK constraint storing the enum *value* (e.g. 'P1', 'resolved')."""
    return SAEnum(
        enum_cls,
        native_enum=False,
        length=32,
        values_callable=lambda members: [m.value for m in members],
        validate_strings=True,
        create_constraint=True,
        name=f"{enum_cls.__name__.lower()}_enum",
        **kwargs,
    )


def uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
