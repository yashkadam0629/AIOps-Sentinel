"""WebSocket fan-out of agent and incident events.

Clients connect to /ws/activity (everything) or /ws/incidents/{id} (one incident)
and must send {"token": "<JWT>"} as their first message. Events are pushed as
JSON. A reconnecting client can pass ?since=<seq> on an incident channel to
receive missed events from the database first.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

from fastapi import WebSocket

from backend.events.event_bus import AgentEvent
from backend.utils.logger import get_logger

logger = get_logger(__name__)


@dataclass(eq=False)
class Client:
    socket: WebSocket
    incident_id: str | None  # None = all events
    queue: asyncio.Queue[str]


class WebSocketHub:
    def __init__(self) -> None:
        self.clients: set[Client] = set()

    async def on_event(self, event: AgentEvent) -> None:
        if not self.clients:
            return
        message = json.dumps({"type": "event", **event.model_dump(mode="json")})
        for client in list(self.clients):
            if client.incident_id is None or client.incident_id == event.incident_id:
                try:
                    client.queue.put_nowait(message)
                except asyncio.QueueFull:
                    logger.warning("dropping slow websocket client")
                    self.clients.discard(client)

    def register(self, socket: WebSocket, incident_id: str | None) -> Client:
        client = Client(socket=socket, incident_id=incident_id, queue=asyncio.Queue(maxsize=500))
        self.clients.add(client)
        return client

    def unregister(self, client: Client) -> None:
        self.clients.discard(client)


_hub = WebSocketHub()


def get_hub() -> WebSocketHub:
    return _hub
