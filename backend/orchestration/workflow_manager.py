"""Runs, pauses, resumes and recovers incident workflow threads.

* One LangGraph thread per detection attempt; thread id = incident id.
* Threads run as background asyncio tasks so API calls return immediately.
* Paused threads (waiting for approval) live only in the Postgres checkpoint, so
  they survive restarts. `recover()` re-attaches to them at startup and resumes
  any thread that was interrupted mid-step by a crash.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from langgraph.types import Command
from sqlalchemy import select

from backend.events.event_bus import AgentEvent, get_event_bus
from backend.orchestration.incident_graph import compile_graph
from backend.utils.logger import get_logger

logger = get_logger(__name__)

RECURSION_LIMIT = 80


class WorkflowManager:
    def __init__(self, checkpointer: Any) -> None:
        self.checkpointer = checkpointer
        self.graph = compile_graph(checkpointer)
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._created: dict[str, asyncio.Future[str | None]] = {}
        get_event_bus().subscribe(self._on_event)

    def close(self) -> None:
        get_event_bus().unsubscribe(self._on_event)

    @staticmethod
    def config(thread_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": thread_id}, "recursion_limit": RECURSION_LIMIT}

    async def _on_event(self, event: AgentEvent) -> None:
        if event.event_type == "incident_created" and event.incident_id in self._created:
            future = self._created[event.incident_id]
            if not future.done():
                future.set_result(event.incident_id)

    # ------------------------------------------------------------------ start / resume
    async def start(self, mode: str, *, simulation_run_id: str | None = None, alert: dict[str, Any] | None = None,
                    wait_seconds: float = 60.0, thread_id: str | None = None) -> dict[str, Any]:
        """Start a detection + investigation thread. Waits until the incident exists (or detection ends)."""
        thread_id = thread_id or str(uuid.uuid4())
        initial: dict[str, Any] = {"thread_id": thread_id, "mode": mode, "simulation_run_id": simulation_run_id,
                                   "evidence": [], "counters": {}, "status": "detecting"}
        if alert is not None:
            initial["alert"] = alert
        future: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        self._created[thread_id] = future
        task = asyncio.create_task(self._run(thread_id, initial))
        self._tasks[thread_id] = task
        try:
            done, _ = await asyncio.wait({future, task}, timeout=wait_seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self._created.pop(thread_id, None)
        incident_id = future.result() if future.done() else None
        snapshot = await self.graph.aget_state(self.config(thread_id))
        values = snapshot.values or {}
        return {"thread_id": thread_id, "incident_id": incident_id or values.get("incident_id"),
                "incident_code": values.get("incident_code"), "status": values.get("status"),
                "duplicate_of": values.get("duplicate_of")}

    async def resume(self, thread_id: str, value: dict[str, Any]) -> None:
        if not await self.is_waiting(thread_id):
            raise RuntimeError(f"thread {thread_id} is not waiting for input")
        self._tasks[thread_id] = asyncio.create_task(self._run(thread_id, Command(resume=value)))

    async def _run(self, thread_id: str, payload: Any) -> None:
        try:
            await self.graph.ainvoke(payload, self.config(thread_id))
            snapshot = await self.graph.aget_state(self.config(thread_id))
            if snapshot.next:
                logger.info("thread %s paused at %s", thread_id, snapshot.next)
        except Exception:
            logger.exception("workflow thread %s crashed", thread_id)
            await get_event_bus().publish(AgentEvent(
                incident_id=thread_id, event_type="workflow_error", status="failed",
                summary="Workflow crashed; it will be resumed from the last checkpoint on restart"))

    # ------------------------------------------------------------------ inspection
    async def state(self, thread_id: str) -> dict[str, Any]:
        snapshot = await self.graph.aget_state(self.config(thread_id))
        interrupts = [i.value for t in snapshot.tasks for i in getattr(t, "interrupts", ())]
        return {"values": snapshot.values or {}, "next": list(snapshot.next), "interrupts": interrupts}

    async def is_waiting(self, thread_id: str) -> bool:
        return bool((await self.state(thread_id))["interrupts"])

    async def wait(self, thread_id: str, timeout: float = 120.0) -> None:
        task = self._tasks.get(thread_id)
        if task is not None:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)

    def running(self) -> list[str]:
        return [t for t, task in self._tasks.items() if not task.done()]

    # ------------------------------------------------------------------ recovery
    async def recover(self) -> dict[str, int]:
        """Re-attach to open incidents after a restart."""
        from backend.database import get_session_factory
        from backend.models import Incident
        from backend.services.incident_service import OPEN_STATUSES

        paused = resumed = 0
        async with get_session_factory()() as session:
            rows = (await session.scalars(select(Incident).where(Incident.status.in_(list(OPEN_STATUSES)),
                                                                 Incident.graph_thread_id.is_not(None)))).all()
        for incident in rows:
            thread_id = incident.graph_thread_id
            assert thread_id is not None
            info = await self.state(thread_id)
            if info["interrupts"]:
                paused += 1
            elif info["next"]:
                resumed += 1
                logger.info("resuming interrupted thread %s at %s", thread_id, info["next"])
                self._tasks[thread_id] = asyncio.create_task(self._run(thread_id, None))
        if paused or resumed:
            logger.info("Recovered workflows: %d waiting for approval, %d resumed", paused, resumed)
        return {"waiting_for_approval": paused, "resumed": resumed}


_manager: WorkflowManager | None = None


def get_workflow_manager() -> WorkflowManager:
    if _manager is None:
        raise RuntimeError("workflow manager not started")
    return _manager


def set_workflow_manager(manager: WorkflowManager | None) -> None:
    global _manager
    if _manager is not None and manager is not _manager:
        _manager.close()
    _manager = manager
