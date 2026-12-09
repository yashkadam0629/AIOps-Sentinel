"""Event-loop factory that works on Windows.

psycopg's async driver (used by the LangGraph Postgres checkpointer) cannot run on
Windows' default ProactorEventLoop, and uvicorn picks the Proactor loop on Windows.
`run.py` therefore passes this factory to uvicorn (`loop="module:function"`).
On Linux/macOS it is the same SelectorEventLoop uvicorn would use anyway.

Uvicorn (>=0.36) calls a custom loop factory with no arguments and expects a new
event loop back.
"""

from __future__ import annotations

import asyncio


def selector_loop_factory() -> asyncio.AbstractEventLoop:
    return asyncio.SelectorEventLoop()
