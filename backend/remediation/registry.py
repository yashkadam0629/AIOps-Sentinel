"""Allow-list of executable remediation actions.

This registry is the ONLY way the platform can change infrastructure. An action is
a decorated Python function with a fixed tier, a parameter schema, a timeout and a
retry limit. Agents (and the LLM) can only *name* an action id that exists here and
supply parameters that pass validation. No code path builds a shell command.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from backend.models.enums import ActionTier
from backend.sources.base import InfraBackend
from backend.utils.exceptions import PolicyViolationError

ActionFn = Callable[[InfraBackend, str, dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class ActionSpec:
    id: str
    tier: ActionTier
    description: str
    params_model: type[BaseModel]
    fn: ActionFn
    timeout_seconds: float = 30.0
    max_retries: int = 1
    rollback_id: str | None = None
    risks: tuple[str, ...] = ()
    expected_outcome: str = ""

    def validate_params(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            return self.params_model.model_validate(params).model_dump()
        except ValidationError as exc:
            raise PolicyViolationError(f"invalid parameters for {self.id}",
                                       details={"errors": exc.errors(include_url=False)}) from exc


_REGISTRY: dict[str, ActionSpec] = {}


def register(
    action_id: str,
    *,
    tier: ActionTier,
    description: str,
    params: type[BaseModel],
    timeout_seconds: float = 30.0,
    max_retries: int = 1,
    rollback_id: str | None = None,
    risks: tuple[str, ...] = (),
    expected_outcome: str = "",
) -> Callable[[ActionFn], ActionFn]:
    def decorator(fn: ActionFn) -> ActionFn:
        if action_id in _REGISTRY:
            raise ValueError(f"action {action_id} registered twice")
        _REGISTRY[action_id] = ActionSpec(action_id, tier, description, params, fn, timeout_seconds,
                                          max_retries, rollback_id, risks, expected_outcome)
        return fn

    return decorator


def get_action(action_id: str) -> ActionSpec:
    # Import here so the decorators in actions.py have run.
    from backend.remediation import actions  # noqa: F401

    spec = _REGISTRY.get(action_id)
    if spec is None:
        raise PolicyViolationError(f"action {action_id!r} is not in the allow-list")
    return spec


def all_actions() -> list[ActionSpec]:
    from backend.remediation import actions  # noqa: F401

    return sorted(_REGISTRY.values(), key=lambda a: (a.tier.value, a.id))
