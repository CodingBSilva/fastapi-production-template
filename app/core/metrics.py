"""
Prometheus metrics.

Gunicorn runs several worker processes and each keeps its own counters in
memory. Without multiprocess mode a scrape of /metrics would return the numbers
of whichever worker happened to answer, and totals would jump between scrapes.
"""

import os

from fastapi import FastAPI, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    CollectorRegistry,
    generate_latest,
    multiprocess,
)
from prometheus_fastapi_instrumentator import Instrumentator

# Probes and the metrics endpoint itself would only add noise to latency stats
# (the container health check alone hits /livez every few seconds).
EXCLUDED_HANDLERS = ["/metrics", "/livez", "/readyz", "/healthz"]


def _render_metrics() -> Response:
    """
    Serve metrics for the whole service, not just the worker that got the scrape.

    gunicorn.conf.py sets PROMETHEUS_MULTIPROC_DIR, which makes every worker
    write its counters to disk; here they are aggregated at scrape time.
    """
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        # A fresh registry per scrape: the collector reads the files each time,
        # and reusing one would register duplicate collectors.
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
    else:
        # Single process (for example `uvicorn --reload` in development).
        registry = REGISTRY
    return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)


def setup_metrics(app: FastAPI) -> None:
    Instrumentator(excluded_handlers=EXCLUDED_HANDLERS).instrument(app)
    # Our own route instead of Instrumentator.expose(), so the multiprocess
    # behaviour above is explicit and testable.
    app.add_api_route(
        "/metrics", _render_metrics, methods=["GET"], include_in_schema=False
    )
