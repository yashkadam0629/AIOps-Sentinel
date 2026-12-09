"""Small shared helpers: time, IDs, hashing."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timezone


def utcnow() -> datetime:
    """Timezone-aware current UTC time. Use this everywhere instead of datetime.utcnow()."""
    return datetime.now(timezone.utc)


def new_uuid() -> uuid.UUID:
    return uuid.uuid4()


def short_id(prefix: str, length: int = 8) -> str:
    """Readable random id such as `ev_log_7f3a9c21`."""
    return f"{prefix}_{secrets.token_hex(length // 2)}"


def incident_code(year: int, sequence: int) -> str:
    """Human-readable incident id, e.g. INC-2026-0042."""
    return f"INC-{year}-{sequence:04d}"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def duration_ms(start: datetime, end: datetime) -> int:
    return int((end - start).total_seconds() * 1000)
