"""
Structured logging: one JSON object per line on stdout.

Containers should log to stdout and leave collection to the platform (Docker,
Loki, ELK, ...), so there are no log files or rotation to manage here.

This module is called ``logging`` inside the ``app.core`` package. Always import
it as ``app.core.logging``; a plain ``import logging`` elsewhere still resolves
to the standard library.
"""

import json
import logging
import sys
from contextvars import ContextVar
from datetime import datetime, timezone

# Holds the ID of the request being handled. A ContextVar (not a global) keeps
# concurrent requests apart: each request runs in its own task with its own
# copy of the context. Set by RequestContextMiddleware.
request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

# Loggers that servers configure with their own plain-text handlers. They are
# redirected to the root handler so every line comes out as JSON.
_LOGGERS_TO_UNIFY = (
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
    "gunicorn.error",
    "gunicorn.access",
)


class RequestIdFilter(logging.Filter):
    """
    Adds the current request ID to every record that does not carry one.

    Attached to the handler, not to individual loggers, so records from
    third-party libraries and from Uvicorn's access log are covered too.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "request_id", None) is None:
            record.request_id = request_id_var.get()
        return True


class JSONFormatter(logging.Formatter):
    """Formats log records as one JSON object per line (Loki/ELK friendly)."""

    def format(self, record: logging.LogRecord) -> str:
        log_object = {
            # record.created is when the event happened; now() would be when
            # it was formatted, which can differ under load.
            "timestamp": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            # The explicit attribute wins (exception handlers run outside the
            # request context); the ContextVar covers everything else.
            "request_id": getattr(record, "request_id", None) or request_id_var.get(),
            "process_id": record.process,
        }

        if record.exc_info:
            log_object["exception"] = self.formatException(record.exc_info)

        # default=str: a log call must never raise because of an odd value.
        return json.dumps(log_object, default=str)


def _to_level(level: str) -> int:
    # getLevelName returns an int for known names and a "Level X" string for
    # unknown ones; fall back to INFO instead of crashing on a typo in .env.
    value = logging.getLevelName(level.upper())
    return value if isinstance(value, int) else logging.INFO


def setup_logging(level: str = "info") -> None:
    """
    Send all logs, including Uvicorn's and Gunicorn's, to stdout as JSON.

    Safe to call more than once (Gunicorn's config and the app both do): it
    replaces the handlers instead of stacking new ones.
    """
    numeric_level = _to_level(level)

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JSONFormatter())
    handler.addFilter(RequestIdFilter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(numeric_level)

    for name in _LOGGERS_TO_UNIFY:
        server_logger = logging.getLogger(name)
        # Drop the server's own handler and let records bubble up to the root
        # handler, otherwise every line would be printed twice.
        server_logger.handlers.clear()
        server_logger.propagate = True
