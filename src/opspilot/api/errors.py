"""Unified API error model, trace ids and FastAPI exception handlers (interface 00 §4, §9)."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

_STATUS_CODES: dict[int, str] = {
    400: "ERR_INVALID",
    401: "ERR_AUTH",
    403: "ERR_FORBIDDEN",
    404: "ERR_NOT_FOUND",
    409: "ERR_CONFLICT",
    422: "ERR_INVALID",
    429: "ERR_RATE_LIMIT",
    500: "ERR_INTERNAL",
    503: "ERR_AUDIT",
}


class ApiError(Exception):
    """Domain API failure rendered with the unified error envelope."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: dict[str, object] | None = None,
        retryable: bool | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.retryable = (
            retryable if retryable is not None else status_code in {429, 500, 502, 503, 504}
        )
        self.headers = headers


def resolve_trace_id(request: Request) -> str:
    cached = getattr(request.state, "trace_id", None)
    if isinstance(cached, str) and cached:
        return cached
    traceparent = request.headers.get("traceparent")
    if traceparent:
        parts = traceparent.split("-")
        if len(parts) >= 4 and len(parts[1]) == 32:
            return parts[1]
    return uuid.uuid4().hex


def error_payload(
    request: Request,
    *,
    code: str,
    message: str,
    details: dict[str, object] | None = None,
    retryable: bool = False,
) -> dict[str, object]:
    error: dict[str, object] = {
        "code": code,
        "message": message,
        "trace_id": resolve_trace_id(request),
        "retryable": retryable,
    }
    if details is not None:
        error["details"] = details
    return {"error": error}


def _validation_details(exc: RequestValidationError) -> dict[str, object]:
    issues: list[dict[str, object]] = []
    for raw in exc.errors():
        loc = [str(part) for part in raw.get("loc", ())]
        issues.append(
            {
                "loc": loc,
                "msg": str(raw.get("msg", "invalid")),
                "type": str(raw.get("type", "value_error")),
            }
        )
    return {"issues": issues}


def install_error_handlers(app: FastAPI) -> None:
    @app.middleware("http")
    async def add_trace_id(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        trace_id = resolve_trace_id(request)
        request.state.trace_id = trace_id
        response = await call_next(request)
        response.headers.setdefault("X-Trace-Id", trace_id)
        return response

    @app.exception_handler(ApiError)
    async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(
                request,
                code=exc.code,
                message=exc.message,
                details=exc.details,
                retryable=exc.retryable,
            ),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content=error_payload(
                request,
                code="ERR_INVALID",
                message="request validation failed",
                details=_validation_details(exc),
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = _STATUS_CODES.get(exc.status_code, "ERR_INVALID")
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(
                request,
                code=code,
                message=str(exc.detail),
                retryable=exc.status_code in {429, 500, 502, 503, 504},
            ),
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(
        request: Request, exc: Exception
    ) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content=error_payload(
                request,
                code="ERR_INTERNAL",
                message="internal server error",
                retryable=True,
            ),
        )


__all__ = ["ApiError", "error_payload", "install_error_handlers", "resolve_trace_id"]
