"""
Error handling: every error leaves the API in the same envelope.

    {"error": {"code": "...", "message": "...", "request_id": "...", ...}}

Clients get one shape to parse, and the request ID lets them quote the exact
request when reporting a problem.
"""

import logging
import re
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import Settings
from app.core.middleware import (
    REQUEST_ID_HEADER,
    apply_security_headers,
    docs_paths,
    route_path,
)
from app.core.schemas import ErrorDetail, ErrorEnvelope

logger = logging.getLogger("app.core")


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def _envelope(
    code: str,
    message: str,
    request_id: str | None,
    details: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    # exclude_none keeps the body small: no "details": null on a 404.
    return ErrorEnvelope(
        error=ErrorDetail(
            code=code, message=message, request_id=request_id, details=details
        )
    ).model_dump(exclude_none=True)


def _code_for_status(status_code: int) -> str:
    """404 -> NOT_FOUND; unknown codes fall back to HTTP_<code>."""
    try:
        phrase = HTTPStatus(status_code).phrase
    except ValueError:
        return f"HTTP_{status_code}"
    return re.sub(r"[^A-Z0-9]+", "_", phrase.upper()).strip("_")


def register_exception_handlers(app: FastAPI) -> None:
    """
    Needs `app.state.settings` (create_app sets it): the 500 handler reads the
    HSTS and docs settings from there instead of from a module-level global, so
    an app built with custom settings behaves consistently.
    """

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        # Handles FastAPI's HTTPException and Starlette's own 404/405 alike,
        # which is why it listens for the Starlette base class.
        message = exc.detail if isinstance(exc.detail, str) else "Request failed."
        return JSONResponse(
            status_code=exc.status_code,
            content=_envelope(
                _code_for_status(exc.status_code), message, _request_id(request)
            ),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Only location, message and type are returned. The offending input is
        # deliberately not echoed back: it may be a password or a token.
        details = [
            {"loc": list(err["loc"]), "msg": err["msg"], "type": err["type"]}
            for err in exc.errors()
        ]
        return JSONResponse(
            # A literal on purpose: Starlette renamed the constant
            # (..._UNPROCESSABLE_ENTITY to ..._UNPROCESSABLE_CONTENT) and the
            # new name does not exist in older releases.
            status_code=422,
            content=_envelope(
                "VALIDATION_ERROR",
                "Request validation failed.",
                _request_id(request),
                details,
            ),
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        request_id = _request_id(request)
        # The full stack trace goes to the log; the client only gets a generic
        # message, so internals are never leaked.
        logger.error(
            "Unhandled exception on %s",
            request.url.path,
            exc_info=exc,
            extra={"request_id": request_id},
        )

        response = JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=_envelope(
                "INTERNAL_SERVER_ERROR",
                "An unexpected error occurred on the server.",
                request_id,
            ),
        )
        # Starlette runs this handler in its outermost layer, outside
        # RequestContextMiddleware, so the headers that middleware normally adds
        # have to be applied here to keep 500 responses consistent.
        config: Settings = request.app.state.settings
        if request_id:
            response.headers[REQUEST_ID_HEADER] = request_id
        apply_security_headers(
            response.headers,
            route_path(request.scope),
            config.ENABLE_HSTS,
            docs_paths(config.ENABLE_DOCS),
        )
        return response
