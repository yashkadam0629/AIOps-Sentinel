"""Common behaviour for all agents.

`BaseAgent.execute()` wraps the subclass's `run()` with:
* a hard timeout and bounded retries with exponential backoff,
* status events on the event bus (started / completed / failed),
* an execution record (DB in the app, in-memory in tests),
* Prometheus counters, and an in-process stats registry for the Agent Control Center.

Subclasses implement `run()` and `summarize()` only.
"""

from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Generic, Protocol, TypeVar

from pydantic import BaseModel

from backend.events.event_bus import AgentEvent, EventBus, get_event_bus
from backend.infrastructure.app_metrics import AGENT_DURATION, AGENT_RUNS
from backend.llm.base import LLMProvider
from backend.llm.factory import get_llm
from backend.simulation.topology import DEFAULT_TOPOLOGY, Topology
from backend.sources.base import Telemetry
from backend.utils.exceptions import AgentExecutionError
from backend.utils.helpers import utcnow
from backend.utils.logger import get_logger

InT = TypeVar("InT", bound=BaseModel)
OutT = TypeVar("OutT", bound=BaseModel)


class ExecutionRecorder(Protocol):
    async def __call__(self, record: dict[str, Any]) -> None: ...


@dataclass
class AgentContext:
    """Per-run dependencies handed to every agent."""

    telemetry: Telemetry
    incident_id: str | None = None
    topology: Topology = field(default_factory=lambda: DEFAULT_TOPOLOGY)
    llm: LLMProvider = field(default_factory=get_llm)
    bus: EventBus = field(default_factory=get_event_bus)
    recorder: ExecutionRecorder | None = None


@dataclass
class AgentStats:
    status: str = "idle"
    last_execution: datetime | None = None
    executions: int = 0
    successes: int = 0
    failures: int = 0
    total_ms: int = 0
    recent: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=20))

    @property
    def success_rate(self) -> float | None:
        return self.successes / self.executions if self.executions else None

    @property
    def avg_ms(self) -> float | None:
        return self.total_ms / self.executions if self.executions else None


AGENT_STATS: dict[str, AgentStats] = {}


def agent_stats(name: str) -> AgentStats:
    return AGENT_STATS.setdefault(name, AgentStats())


class BaseAgent(ABC, Generic[InT, OutT]):
    name: str = "base"
    display_name: str = "Base agent"
    responsibility: str = ""
    timeout_seconds: float = 60.0
    max_retries: int = 2  # retries after the first attempt

    def __init__(self) -> None:
        self.logger = get_logger(f"agent.{self.name}")

    @abstractmethod
    async def run(self, ctx: AgentContext, inp: InT) -> OutT:
        """Do the work. Raise on failure; the base class handles retries."""

    @abstractmethod
    def summarize(self, out: OutT) -> tuple[str, float | None, list[str]]:
        """(one-line summary, confidence or None, evidence keys) for events and records."""

    async def execute(self, ctx: AgentContext, inp: InT) -> OutT:
        stats = agent_stats(self.name)
        stats.status = "running"
        await ctx.bus.publish(AgentEvent(incident_id=ctx.incident_id, event_type="agent_started",
                                         agent=self.name, status="running",
                                         summary=f"{self.display_name} started"))
        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 2):
            started_at = utcnow()
            t0 = time.perf_counter()
            try:
                out = await asyncio.wait_for(self.run(ctx, inp), timeout=self.timeout_seconds)
            except Exception as exc:  # includes asyncio.TimeoutError
                last_error = exc
                elapsed = int((time.perf_counter() - t0) * 1000)
                reason = "timeout" if isinstance(exc, asyncio.TimeoutError) else f"{type(exc).__name__}: {exc}"
                self.logger.warning("attempt %d failed: %s", attempt, reason)
                await self._record(ctx, inp, None, "failed", started_at, elapsed, attempt, reason, None, "")
                if attempt <= self.max_retries:
                    await asyncio.sleep(min(0.2 * 2 ** (attempt - 1), 2.0))
                    continue
                break
            elapsed = int((time.perf_counter() - t0) * 1000)
            summary, confidence, evidence_keys = self.summarize(out)
            await self._record(ctx, inp, out, "completed", started_at, elapsed, attempt, None, confidence, summary)
            stats.status = "completed"
            await ctx.bus.publish(AgentEvent(incident_id=ctx.incident_id, event_type="agent_completed",
                                             agent=self.name, status="completed", summary=summary,
                                             evidence_keys=evidence_keys,
                                             data={"confidence": confidence, "duration_ms": elapsed}))
            return out

        stats.status = "failed"
        reason = "timeout" if isinstance(last_error, asyncio.TimeoutError) else str(last_error)
        await ctx.bus.publish(AgentEvent(incident_id=ctx.incident_id, event_type="agent_failed",
                                         agent=self.name, status="failed",
                                         summary=f"{self.display_name} failed: {reason}"[:300]))
        raise AgentExecutionError(f"{self.name} failed after {self.max_retries + 1} attempts: {reason}")

    async def _record(
        self,
        ctx: AgentContext,
        inp: InT,
        out: OutT | None,
        status: str,
        started_at: datetime,
        elapsed_ms: int,
        attempt: int,
        error: str | None,
        confidence: float | None,
        summary: str,
    ) -> None:
        stats = agent_stats(self.name)
        stats.executions += 1
        stats.total_ms += elapsed_ms
        stats.last_execution = utcnow()
        if status == "completed":
            stats.successes += 1
        else:
            stats.failures += 1
        stats.recent.appendleft({"ts": stats.last_execution.isoformat(), "incident_id": ctx.incident_id,
                                 "status": status, "duration_ms": elapsed_ms, "summary": summary or error or ""})
        AGENT_RUNS.labels(self.name, status).inc()
        AGENT_DURATION.labels(self.name).observe(elapsed_ms / 1000)
        if ctx.recorder is None:
            return
        try:
            await ctx.recorder({
                "incident_id": ctx.incident_id, "agent_name": self.name, "status": status, "attempt": attempt,
                "started_at": started_at, "finished_at": utcnow(), "duration_ms": elapsed_ms,
                "confidence": confidence, "summary": summary[:500],
                "input_data": inp.model_dump(mode="json"),
                "output_data": out.model_dump(mode="json") if out is not None else {},
                "error": error,
            })
        except Exception as exc:
            self.logger.warning("execution recorder failed: %s", exc)
