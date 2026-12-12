"""
Request context: correlation ID, timing and security headers.

Written as a plain ASGI middleware rather than on top of BaseHTTPMiddleware.
BaseHTTPMiddleware runs the app in extra tasks and wraps the response in a
stream, which interacts badly with background tasks, streaming responses and
context variables. The ASGI form touches only the response headers and nothing
else.
"""

import re
import time
import uuid
from collections.abc import Collection

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import request_id_var

REQUEST_ID_HEADER = "X-Request-ID"

# An ID supplied by a caller ends up in response headers and log lines, so it
# is only trusted if it is short and made of harmless characters.
_VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")

# Swagger UI and ReDoc load scripts from a CDN, so the strict CSP below would
# break them. Matched as exact paths (relative to ROOT_PATH), so an application
# route that merely ends in "/docs" still gets the strict policy.
DEFAULT_DOCS_PATHS = frozenset({"/docs", "/redoc", "/docs/oauth2-redirect"})


def docs_paths(enable_docs: bool) -> frozenset[str]:
    """The paths that need a relaxed CSP: none when the docs are switched off."""
    return DEFAULT_DOCS_PATHS if enable_docs else frozenset()


def route_path(scope: Scope) -> str:
    """
    The request path relative to ROOT_PATH.

    Depending on the proxy, the server passes the path with or without the
    prefix; both forms must map to the same route.
    """
    path = scope.get("path", "")
    root_path = scope.get("root_path", "")
    # The boundary check keeps "/apiary" from matching a root path of "/api".
    if root_path and (path == root_path or path.startswith(root_path + "/")):
        return path[len(root_path) :] or "/"
    return path


def resolve_request_id(candidate: str | None) -> str:
    """Keep a well-formed upstream request ID, otherwise generate a new one."""
    if candidate and _VALID_REQUEST_ID.fullmatch(candidate):
        return candidate
    return str(uuid.uuid4())


def apply_security_headers(
    headers: MutableHeaders,
    path: str = "",
    enable_hsts: bool = False,
    relaxed_csp_paths: Collection[str] = DEFAULT_DOCS_PATHS,
) -> None:
    """
    Hardening headers shared by the middleware and the 500 error handler.

    `path` is the route path (see route_path). X-XSS-Protection is deliberately
    absent: it is deprecated, and the legacy browser filter it controlled could
    itself introduce vulnerabilities.
    """
    headers["X-Content-Type-Options"] = "nosniff"
    headers["X-Frame-Options"] = "DENY"
    headers["Referrer-Policy"] = "no-referrer"
    if path.rstrip("/") not in relaxed_csp_paths:
        headers["Content-Security-Policy"] = (
            "default-src 'none'; frame-ancestors 'none'"
        )
    if enable_hsts:
        # No includeSubDomains: it would also pin sibling subdomains to HTTPS,
        # which can lock people out of services that are not ready for it.
        headers["Strict-Transport-Security"] = "max-age=31536000"


class RequestContextMiddleware:
    """
    Adds a correlation ID, timing and security headers to every HTTP response.

    Unhandled exceptions (500s) are answered by Starlette's outermost layer,
    which sits outside this middleware, so the 500 handler in
    app/core/exceptions.py applies the same headers itself.
    """

    def __init__(
        self,
        app: ASGIApp,
        enable_hsts: bool = False,
        relaxed_csp_paths: Collection[str] = DEFAULT_DOCS_PATHS,
    ) -> None:
        self.app = app
        self.enable_hsts = enable_hsts
        self.relaxed_csp_paths = relaxed_csp_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Lifespan and WebSocket scopes have no HTTP response to decorate.
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = resolve_request_id(Headers(scope=scope).get(REQUEST_ID_HEADER))

        # scope["state"] is what `request.state` reads, so handlers and the
        # error handlers can find the ID without recomputing it.
        scope.setdefault("state", {})["request_id"] = request_id

        # Not reset afterwards on purpose: the exception handlers for 500s run
        # after this middleware has returned and still need the value, and each
        # request has its own task, so nothing leaks into the next request.
        request_id_var.set(request_id)

        path = route_path(scope)
        start_time = time.perf_counter()

        async def send_with_headers(message: Message) -> None:
            # Headers can only be added when the response starts, before the
            # body is streamed.
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
                headers["X-Process-Time"] = f"{time.perf_counter() - start_time:.6f}"
                apply_security_headers(
                    headers, path, self.enable_hsts, self.relaxed_csp_paths
                )
            await send(message)

        await self.app(scope, receive, send_with_headers)
