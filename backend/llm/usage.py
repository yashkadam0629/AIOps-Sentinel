"""Token accounting and cost estimation for every LLM call."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from backend.config import RULES_DIR
from backend.llm.base import LLMRequest, LLMResponse
from backend.utils.helpers import utcnow
from backend.utils.logger import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class Price:
    input_per_million: float
    output_per_million: float


@lru_cache(maxsize=1)
def load_price_table(path: Path = RULES_DIR / "pricing.yaml") -> dict[str, dict[str, Price]]:
    try:
        raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        logger.warning("pricing.yaml not found; costs will show as not priced")
        return {}
    table: dict[str, dict[str, Price]] = {}
    for provider, models in raw.items():
        table[provider] = {
            model: Price(float(p.get("input", 0.0)), float(p.get("output", 0.0)))
            for model, p in (models or {}).items()
        }
    return table


def estimate_cost(provider: str, model: str, prompt_tokens: int, completion_tokens: int) -> float | None:
    """USD estimate, or None when the model has no price entry."""
    models = load_price_table().get(provider, {})
    price = models.get(model) or models.get("*")
    if price is None:
        return None
    return (prompt_tokens * price.input_per_million + completion_tokens * price.output_per_million) / 1_000_000


class DatabaseUsageRecorder:
    """Usage callback that writes one `llm_usage` row per call."""

    async def __call__(self, request: LLMRequest[Any], response: LLMResponse[Any]) -> None:
        # Imported lazily so the LLM package does not require a database at import time.
        from backend.database import get_session_factory
        from backend.models import LLMUsage

        cost = estimate_cost(response.provider, response.model, response.prompt_tokens, response.completion_tokens)
        incident_uuid = None
        if request.incident_id:
            try:
                incident_uuid = uuid.UUID(str(request.incident_id))
            except ValueError:
                incident_uuid = None
        async with get_session_factory()() as session:
            session.add(
                LLMUsage(
                    incident_id=incident_uuid,
                    agent_name=request.agent_name,
                    provider=response.provider,
                    model=response.model,
                    prompt_tokens=response.prompt_tokens,
                    completion_tokens=response.completion_tokens,
                    est_cost_usd=cost or 0.0,
                    latency_ms=response.latency_ms,
                    ts=utcnow(),
                )
            )
            await session.commit()


class InMemoryUsageRecorder:
    """Collects usage in a list; used by tests and by scripts without a database."""

    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    async def __call__(self, request: LLMRequest[Any], response: LLMResponse[Any]) -> None:
        self.records.append(
            {
                "agent": request.agent_name,
                "task": request.task,
                "provider": response.provider,
                "model": response.model,
                "prompt_tokens": response.prompt_tokens,
                "completion_tokens": response.completion_tokens,
                "used_fallback": response.used_fallback,
            }
        )
