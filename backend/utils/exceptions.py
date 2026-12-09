"""Application exception hierarchy and FastAPI handlers.

Every error response uses one shape:
    {"error": {"code": "...", "message": "...", "details": {...}}}
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.utils.logger import get_logger

logger = get_logger(__name__)


class AIOpsError(Exception):
    """Base class for expected, user-facing errors."""

    status_code: int = status.HTTP_400_BAD_REQUEST
    code: str = "aiops_error"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class NotFoundError(AIOpsError):
    status_code = status.HTTP_404_NOT_FOUND
    code = "not_found"


class ConflictError(AIOpsError):
    status_code = status.HTTP_409_CONFLICT
    code = "conflict"


class AuthenticationError(AIOpsError):
    status_code = status.HTTP_401_UNAUTHORIZED
    code = "unauthenticated"


class PermissionDeniedError(AIOpsError):
    status_code = status.HTTP_403_FORBIDDEN
    code = "forbidden"


class ValidationFailedError(AIOpsError):
    status_code = 422
    code = "validation_failed"


class ServiceUnavailableError(AIOpsError):
    """A dependency (database, Chroma, Prometheus, LLM) is unreachable."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "service_unavailable"


class LLMError(AIOpsError):
    status_code = status.HTTP_502_BAD_GATEWAY
    code = "llm_error"


class LLMNotConfiguredError(LLMError):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "llm_not_configured"


class AgentExecutionError(AIOpsError):
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    code = "agent_failed"


class PolicyViolationError(AIOpsError):
    """Raised when a remediation action is not permitted by the safety policy."""

    status_code = status.HTTP_403_FORBIDDEN
    code = "policy_violation"


def _body(code: str, message: str, details: Any = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": details or {}}}


def register_exception_handlers(app: FastAPI) -> None:
    """Attach handlers so every error leaves the API in the shared shape."""

    @app.exception_handler(AIOpsError)
    async def _aiops_error(_: Request, exc: AIOpsError) -> JSONResponse:
        if exc.status_code >= 500:
            logger.error("%s: %s", exc.code, exc.message)
        return JSONResponse(status_code=exc.status_code, content=_body(exc.code, exc.message, exc.details))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_body(f"http_{exc.status_code}", str(exc.detail)),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"loc": list(err.get("loc", [])), "msg": err.get("msg"), "type": err.get("type")}
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content=_body("validation_failed", "Request validation failed", {"errors": errors}),
        )

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error: %s", exc)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=_body("internal_error", "An unexpected error occurred"),
        )
