"""Schemas shared across endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorResponse(BaseModel):
    """Shape of every error the API returns."""

    error: ErrorDetail


class ComponentHealth(BaseModel):
    name: str
    ok: bool
    required: bool
    detail: str


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded", "down"]
    app: str
    version: str
    environment: str
    time: datetime
    uptime_seconds: float
    components: list[ComponentHealth]


class Page(BaseModel):
    """Generic pagination envelope."""

    items: list[Any]
    total: int
    page: int
    page_size: int
