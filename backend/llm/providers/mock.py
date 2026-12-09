"""Deterministic mock provider.

Used by the test-suite and whenever no API key is configured. It never invents
analysis: it returns the caller's own deterministic `fallback` (which every agent
computes from evidence anyway). When a caller gives no fallback, it builds the
smallest object that satisfies the requested schema, so the pipeline still runs.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel

from backend.llm.base import LLMProvider, LLMRequest, LLMResponse, RawCompletion, T


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _minimal_value(schema: dict[str, Any], defs: dict[str, Any]) -> Any:
    """Smallest JSON value matching a (Pydantic-generated) JSON schema node."""
    if "$ref" in schema:
        return _minimal_value(defs[schema["$ref"].split("/")[-1]], defs)
    if "default" in schema:
        return schema["default"]
    if "enum" in schema:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            options = [s for s in schema[key] if s.get("type") != "null"] or schema[key]
            return _minimal_value(options[0], defs)
    kind = schema.get("type")
    if kind == "object":
        required = schema.get("required", [])
        props = schema.get("properties", {})
        return {name: _minimal_value(props[name], defs) for name in required if name in props}
    if kind == "array":
        return []
    if kind == "string":
        return "Not available (mock LLM)."
    if kind == "integer":
        return int(schema.get("minimum", 0))
    if kind == "number":
        return float(schema.get("minimum", 0.0))
    if kind == "boolean":
        return False
    return None


def minimal_instance(model: type[T]) -> T:
    schema = model.model_json_schema()
    return model.model_validate(_minimal_value(schema, schema.get("$defs", {})))


class MockLLMProvider(LLMProvider):
    name = "mock"

    def __init__(self, model: str = "mock-deterministic", **kwargs: Any) -> None:
        super().__init__(model, **kwargs)
        self.calls: list[LLMRequest[Any]] = []  # inspected by tests

    async def _complete(self, system: str, prompt: str, *, json_mode: bool, max_tokens: int) -> RawCompletion:
        # Not used: generate() is overridden so the fallback object can be returned as-is.
        raise NotImplementedError

    async def generate(self, request: LLMRequest[T]) -> LLMResponse[T]:
        self.calls.append(request)
        parsed: T | None = None
        if request.response_schema is not None:
            if isinstance(request.fallback, request.response_schema):
                parsed = request.fallback
            else:
                parsed = minimal_instance(request.response_schema)
            text = parsed.model_dump_json()
        elif isinstance(request.fallback, BaseModel):
            text = request.fallback.model_dump_json()
        elif isinstance(request.fallback, str):
            text = request.fallback
        else:
            text = json.dumps({"note": "mock LLM: no fallback supplied"})

        response: LLMResponse[T] = LLMResponse(
            text=text,
            parsed=parsed,
            provider=self.name,
            model=self.model,
            prompt_tokens=_estimate_tokens(request.system + request.prompt),
            completion_tokens=_estimate_tokens(text),
            latency_ms=0,
        )
        await self._record(request, response)
        return response
