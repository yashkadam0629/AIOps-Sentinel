"""Non-serialisable dependencies for running graph threads.

LangGraph checkpoints only the JSON state. Telemetry sources, the LLM, the vector
store and recorders are looked up at run time by the thread's `mode`, so a
thread resumed after a restart gets fresh, working dependencies.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from langchain_core.runnables import RunnableConfig

from backend.agents.base_agent import AgentContext, ExecutionRecorder
from backend.events.event_bus import EventBus, get_event_bus
from backend.llm.base import LLMProvider
from backend.llm.factory import get_llm
from backend.rag.vector_store import VectorStore, get_vector_store
from backend.simulation.topology import DEFAULT_TOPOLOGY, Topology
from backend.sources.base import Telemetry

TelemetryFactory = Callable[[], Telemetry]


@dataclass
class Runtime:
    telemetry_factories: dict[str, TelemetryFactory] = field(default_factory=dict)
    recorder: ExecutionRecorder | None = None
    persist: bool = True  # False in unit tests that run without a database
    verify_settle_seconds: float = 90.0
    vector_store: VectorStore | None = None
    llm: LLMProvider | None = None
    bus: EventBus | None = None
    topology: Topology = field(default_factory=lambda: DEFAULT_TOPOLOGY)
    # Per-thread telemetry (incident replay runs against its own reconstructed environment).
    thread_telemetry: dict[str, Telemetry] = field(default_factory=dict)

    def telemetry(self, mode: str, thread_id: str | None = None) -> Telemetry:
        if thread_id and thread_id in self.thread_telemetry:
            return self.thread_telemetry[thread_id]
        try:
            return self.telemetry_factories[mode]()
        except KeyError as exc:
            raise RuntimeError(f"no telemetry registered for mode {mode!r}") from exc

    def context(self, mode: str, incident_id: str | None, thread_id: str | None = None) -> AgentContext:
        return AgentContext(
            telemetry=self.telemetry(mode, thread_id), incident_id=incident_id, topology=self.topology,
            llm=self.llm or get_llm(), bus=self.bus or get_event_bus(), recorder=self.recorder,
        )

    def store(self) -> VectorStore:
        return self.vector_store or get_vector_store()


_runtime = Runtime()


def get_runtime() -> Runtime:
    return _runtime


def set_runtime(runtime: Runtime) -> None:
    global _runtime
    _runtime = runtime


def runtime_from(config: RunnableConfig | None) -> Runtime:
    return get_runtime()
