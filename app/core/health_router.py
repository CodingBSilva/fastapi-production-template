"""
Health probes.

    /livez    the process is up. Never checks dependencies, so an outage of a
              database cannot make an orchestrator restart healthy containers.
    /readyz   ready to receive traffic. 503 when a registered check fails, so a
              load balancer stops routing to this instance.
    /healthz  detailed status for dashboards.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse

from app.core.config import Settings
from app.core.schemas import HealthResponse, ReadinessResponse

logger = logging.getLogger("app.core")

router = APIRouter(tags=["System & Operations"])

# A health check is an async callable returning True when the dependency is OK.
HealthCheck = Callable[[], Awaitable[bool]]

# A hung dependency must not hang the probe: an unanswered /readyz is worse than
# one that reports "failing".
CHECK_TIMEOUT_SECONDS = 2.0

# Each worker process builds its own registry when it imports the app, so
# registrations must happen at import/startup time (see create_app()).
_checks: dict[str, HealthCheck] = {}


def register_check(name: str, check: HealthCheck) -> None:
    """
    Register a dependency check used by /readyz and /healthz.

    Example (in your own code, e.g. app/api/checks.py):

        async def database_ok() -> bool:
            return await db.ping()

        register_check("database", database_ok)
    """
    if name in _checks:
        # Two modules registering the same name would silently hide one check.
        logger.warning("Health check %r is already registered, replacing it", name)
    _checks[name] = check


def clear_checks() -> None:
    """Remove all registered checks. Intended for tests."""
    _checks.clear()


async def _run_check(name: str, check: HealthCheck) -> tuple[str, str]:
    try:
        ok = await asyncio.wait_for(check(), timeout=CHECK_TIMEOUT_SECONDS)
    except Exception:
        # Raising, timing out and returning False are all "not healthy"; the
        # probe itself must never turn into a 500.
        logger.exception("Health check %r failed", name)
        return name, "failing"
    return name, "ok" if ok else "failing"


async def run_checks() -> dict[str, str]:
    # Concurrent, so several slow checks cost one timeout, not the sum.
    results = await asyncio.gather(*(_run_check(n, c) for n, c in _checks.items()))
    return dict(results)


@router.get("/livez", status_code=status.HTTP_200_OK)
async def liveness_probe() -> dict[str, str]:
    """Liveness probe: the process is up. Never checks dependencies."""
    return {"status": "alive"}


@router.get(
    "/readyz",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse}},
)
async def readiness_probe() -> ReadinessResponse | JSONResponse:
    """Readiness probe: 200 when every registered check passes, otherwise 503."""
    checks = await run_checks()
    ready = all(result == "ok" for result in checks.values())
    body = ReadinessResponse(status="ready" if ready else "not_ready", checks=checks)
    if ready:
        return body
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content=body.model_dump()
    )


@router.get("/healthz", response_model=HealthResponse)
async def full_health_check(request: Request) -> HealthResponse:
    """Detailed status for dashboards. Always 200; read `status` for the verdict."""
    config: Settings = request.app.state.settings
    checks = await run_checks()
    healthy = all(result == "ok" for result in checks.values())
    return HealthResponse(
        status="healthy" if healthy else "degraded",
        service=config.APP_NAME,
        version=config.APP_VERSION,
        environment=config.ENVIRONMENT,
        checks=checks,
    )
