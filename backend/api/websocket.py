"""WebSocket endpoints for live agent activity and incident updates."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from backend.database import get_session_factory
from backend.events.websocket_hub import get_hub
from backend.models import IncidentEvent
from backend.security.permissions import user_from_token
from backend.utils.exceptions import AuthenticationError

router = APIRouter()


async def _authenticate(socket: WebSocket) -> bool:
    try:
        raw = await asyncio.wait_for(socket.receive_text(), timeout=10)
        token = json.loads(raw).get("token")
        async with get_session_factory()() as session:
            await user_from_token(token, session)
        return True
    except (asyncio.TimeoutError, ValueError, AuthenticationError, AttributeError):
        await socket.send_text(json.dumps({"type": "error", "message": "authentication required"}))
        await socket.close(code=4401)
        return False


async def _serve(socket: WebSocket, incident_id: str | None, since: int | None) -> None:
    await socket.accept()
    if not await _authenticate(socket):
        return
    hub = get_hub()
    client = hub.register(socket, incident_id)
    try:
        await socket.send_text(json.dumps({"type": "hello", "channel": incident_id or "activity"}))
        if incident_id and since is not None:
            async with get_session_factory()() as session:
                rows = (await session.scalars(select(IncidentEvent).where(
                    IncidentEvent.incident_id == uuid.UUID(incident_id), IncidentEvent.seq > since)
                    .order_by(IncidentEvent.seq))).all()
            for r in rows:
                await socket.send_text(json.dumps({"type": "event", "replay": True, "seq": r.seq,
                                                   "incident_id": incident_id, "event_type": r.event_type,
                                                   "agent": r.agent, "summary": r.summary,
                                                   "status": r.payload.get("status"), "ts": r.ts.isoformat()}))

        async def pump() -> None:
            while True:
                await socket.send_text(await client.queue.get())

        async def listen() -> None:
            while True:
                await socket.receive_text()  # keep-alive pings from the browser

        tasks = [asyncio.create_task(pump()), asyncio.create_task(listen())]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        for task in done:
            with contextlib.suppress(WebSocketDisconnect, RuntimeError):
                task.result()
    except WebSocketDisconnect:
        pass
    finally:
        hub.unregister(client)


@router.websocket("/ws/activity")
async def activity(socket: WebSocket) -> None:
    await _serve(socket, None, None)


@router.websocket("/ws/incidents/{incident_id}")
async def incident_channel(socket: WebSocket, incident_id: uuid.UUID, since: int | None = None) -> None:
    await _serve(socket, str(incident_id), since)
