"""
Application factory.

This is the only place where the pieces are assembled, so the order of the
moving parts (middleware, handlers, routers) can be read top to bottom.
"""

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import router as items_router
from app.core.config import Settings
from app.core.config import settings as default_settings
from app.core.exceptions import register_exception_handlers
from app.core.health_router import router as health_router
from app.core.logging import setup_logging
from app.core.metrics import setup_metrics
from app.core.middleware import REQUEST_ID_HEADER, RequestContextMiddleware, docs_paths

logger = logging.getLogger(__name__)

# Explicit allowlists (least privilege) instead of "*". A browser client that
# sends other custom headers or uses other methods must be added here.
CORS_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
CORS_HEADERS = ["Authorization", "Content-Type", REQUEST_ID_HEADER]


def _warn_about_risky_settings(config: Settings) -> None:
    # Warnings, not errors: both settings are legitimate in the right setup, but
    # they should never be there by accident.
    if config.ENVIRONMENT.lower() == "production" and config.ENABLE_DOCS:
        logger.warning(
            "API docs are enabled while ENVIRONMENT=production. Set "
            "ENABLE_DOCS=false to remove /docs, /redoc and /openapi.json."
        )
    if "*" in config.cors_origins:
        logger.warning(
            "ALLOWED_ORIGINS contains '*': any website can call this API from "
            "a browser."
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    """
    Build the application.

    `settings` defaults to the instance read from the environment. Pass your own
    in tests to exercise a configuration (docs off, HSTS on, an allowed origin).
    Test apps should set ENABLE_METRICS=False: Prometheus metrics live in a
    process-wide registry and cannot be registered twice.
    """
    config = settings or default_settings
    _warn_about_risky_settings(config)

    app = FastAPI(
        title=config.APP_NAME,
        description="Generic, production-grade FastAPI service template.",
        version=config.APP_VERSION,
        root_path=config.ROOT_PATH,
        # Setting a URL to None removes the route entirely.
        docs_url="/docs" if config.ENABLE_DOCS else None,
        redoc_url="/redoc" if config.ENABLE_DOCS else None,
        openapi_url="/openapi.json" if config.ENABLE_DOCS else None,
    )
    # Read by the 500 handler and /healthz, so they follow the settings this
    # app was built with.
    app.state.settings = config

    # Starlette wraps middleware in reverse: the one added last is the
    # outermost. RequestContextMiddleware goes last so that its headers also
    # appear on responses produced by CORS, such as a rejected preflight.
    app.add_middleware(
        CORSMiddleware,
        # Empty by default: no browser origin may call the API until it is
        # listed in ALLOWED_ORIGINS. Credentials stay off so an allowed origin
        # cannot ride on a user's cookies.
        allow_origins=config.cors_origins,
        allow_credentials=False,
        allow_methods=CORS_METHODS,
        allow_headers=CORS_HEADERS,
        # Without this, browser code on an allowed origin cannot read the
        # request ID from the response.
        expose_headers=[REQUEST_ID_HEADER],
    )
    app.add_middleware(
        RequestContextMiddleware,
        enable_hsts=config.ENABLE_HSTS,
        relaxed_csp_paths=docs_paths(config.ENABLE_DOCS),
    )
    register_exception_handlers(app)

    # Core infrastructure (leave alone) ...
    app.include_router(health_router)

    # ... and your domain routers (add yours here).
    app.include_router(items_router)

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        return {"service": config.APP_NAME, "version": config.APP_VERSION}

    # Last, because the instrumentation adds its own middleware layer, which
    # then wraps everything above and times the complete request.
    if config.ENABLE_METRICS:
        setup_metrics(app)

    return app


# Logging is process-wide, so it is configured once here and not inside
# create_app(): building extra apps (in tests) must not reconfigure it.
setup_logging(default_settings.LOG_LEVEL)

# The import target for the server: `gunicorn app.main:app`.
app = create_app()
