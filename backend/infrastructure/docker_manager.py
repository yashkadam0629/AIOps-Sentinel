"""Docker operations for remediation, restricted to containers labelled aiops.managed=true.

The Docker SDK talks to Docker Desktop through its named pipe on Windows and the
Unix socket elsewhere; `docker.from_env()` picks the right one.
"""

from __future__ import annotations

import asyncio
from typing import Any

from backend.utils.exceptions import PermissionDeniedError, ServiceUnavailableError
from backend.utils.logger import get_logger

logger = get_logger(__name__)
MANAGED_LABEL = "aiops.managed"


class DockerManager:
    def __init__(self) -> None:
        self._client: Any = None

    def _docker(self) -> Any:
        if self._client is None:
            try:
                import docker

                self._client = docker.from_env(timeout=20)
                self._client.ping()
            except Exception as exc:
                self._client = None
                raise ServiceUnavailableError(f"Docker is not reachable: {type(exc).__name__}") from exc
        return self._client

    def _managed(self, name: str) -> Any:
        container = self._docker().containers.get(name)
        if container.labels.get(MANAGED_LABEL) != "true":
            raise PermissionDeniedError(f"container {name} is not managed by AIOps Sentinel")
        return container

    async def restart(self, name: str, timeout: int = 20) -> dict[str, Any]:
        def _restart() -> dict[str, Any]:
            container = self._managed(name)
            container.restart(timeout=timeout)
            container.reload()
            return {"ok": container.status == "running", "detail": f"container {name} restarted ({container.status})"}

        return await asyncio.to_thread(_restart)

    async def status(self, name: str) -> dict[str, Any]:
        def _status() -> dict[str, Any]:
            container = self._managed(name)
            health = container.attrs.get("State", {}).get("Health", {}).get("Status")
            return {"name": name, "status": container.status, "health": health,
                    "started_at": container.attrs.get("State", {}).get("StartedAt")}

        return await asyncio.to_thread(_status)

    async def list_managed(self) -> list[dict[str, Any]]:
        def _list() -> list[dict[str, Any]]:
            items = self._docker().containers.list(all=True, filters={"label": f"{MANAGED_LABEL}=true"})
            return [{"name": c.name, "status": c.status, "image": c.image.tags[0] if c.image.tags else ""} for c in items]

        try:
            return await asyncio.to_thread(_list)
        except ServiceUnavailableError:
            return []


_manager: DockerManager | None = None


def get_docker_manager() -> DockerManager:
    global _manager
    if _manager is None:
        _manager = DockerManager()
    return _manager
