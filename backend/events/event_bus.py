"""In-process publish/subscribe bus for agent and incident events.

Publishers (agents, workflow, approval manager) call `publish()`. Subscribers are
async callables, for example the persister that writes `incident_events` rows
and the WebSocket hub that pushes to browsers. A failing subscriber is logged
and never breaks the publisher.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from backend.utils.helpers import utcnow
from backend.utils.logger import get_logger

logger = get_logger(__name__)


class AgentEvent(BaseModel):
    incident_id: str | None
    event_type: str  # agent_started | agent_completed | agent_failed | status_changed | approval_requested | ...
    agent: str | None = None
    status: str | None = None
    summary: str = ""
    evidence_keys: list[str] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)
    ts: datetime = Field(default_factory=utcnow)
    seq: int | None = None  # filled by the persister


Subscriber = Callable[[AgentEvent], Awaitable[None]]


class EventBus:
    def __init__(self) -> None:
        self._subscribers: list[Subscriber] = []
        self.history: list[AgentEvent] = []  # bounded in-memory copy (agent status page, tests)
        self._max_history = 2000

    def subscribe(self, subscriber: Subscriber) -> None:
        self._subscribers.append(subscriber)

    def unsubscribe(self, subscriber: Subscriber) -> None:
        if subscriber in self._subscribers:
            self._subscribers.remove(subscriber)

    async def publish(self, event: AgentEvent) -> None:
        self.history.append(event)
        if len(self.history) > self._max_history:
            del self.history[: len(self.history) - self._max_history]
        for subscriber in list(self._subscribers):
            try:
                await subscriber(event)
            except Exception as exc:
                logger.warning("event subscriber failed: %s", exc)

    def publish_nowait(self, event: AgentEvent) -> None:
        """Fire-and-forget from sync code running inside the event loop."""
        try:
            asyncio.get_running_loop().create_task(self.publish(event))
        except RuntimeError:
            self.history.append(event)


_bus = EventBus()


def get_event_bus() -> EventBus:
    return _bus


def set_event_bus(bus: EventBus) -> None:
    global _bus
    _bus = bus
