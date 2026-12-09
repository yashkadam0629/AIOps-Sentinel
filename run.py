"""Start the AIOps Sentinel API server.

    python run.py            # http://127.0.0.1:8000  (docs at /docs)
    python run.py --reload   # auto-reload while developing

This wrapper exists so Windows uses a SelectorEventLoop, which the async
PostgreSQL driver used by LangGraph's checkpointer requires.
"""

from __future__ import annotations

import argparse

import uvicorn

from backend.config import get_settings


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the AIOps Sentinel API")
    parser.add_argument("--reload", action="store_true", help="reload on code changes")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    settings = get_settings()
    uvicorn.run(
        "backend.main:app",
        host=args.host or settings.api_host,
        port=args.port or settings.api_port,
        reload=args.reload,
        reload_dirs=["backend"] if args.reload else None,
        loop="backend.utils.event_loop:selector_loop_factory",
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    main()
