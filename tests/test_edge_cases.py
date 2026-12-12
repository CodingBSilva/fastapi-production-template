import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route, WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocket

from app.core import metrics
from app.core.exceptions import _code_for_status
from app.core.middleware import RequestContextMiddleware


def _client(enable_hsts: bool = False) -> TestClient:
    """A minimal Starlette app wrapped only in RequestContextMiddleware."""

    async def index(request):
        return PlainTextResponse("ok")

    async def socket(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_text("hello")
        await websocket.close()

    inner = Starlette(routes=[Route("/", index), WebSocketRoute("/ws", socket)])
    inner.add_middleware(RequestContextMiddleware, enable_hsts=enable_hsts)
    return TestClient(inner)


# -----------------------------------------------------------------------------
# Middleware: opt-in HSTS and non-HTTP scopes
# -----------------------------------------------------------------------------
def test_hsts_header_is_sent_when_enabled():
    response = _client(enable_hsts=True).get("/")
    assert response.headers["Strict-Transport-Security"] == "max-age=31536000"


def test_hsts_header_is_not_sent_when_disabled():
    assert "Strict-Transport-Security" not in _client().get("/").headers


def test_websocket_connections_pass_through_the_middleware():
    with _client().websocket_connect("/ws") as websocket:
        assert websocket.receive_text() == "hello"


# -----------------------------------------------------------------------------
# Error codes derived from HTTP status codes
# -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("status_code", "expected"),
    [(404, "NOT_FOUND"), (503, "SERVICE_UNAVAILABLE"), (499, "HTTP_499")],
)
def test_error_codes_are_derived_from_the_status(status_code, expected):
    assert _code_for_status(status_code) == expected


# -----------------------------------------------------------------------------
# Metrics: the multiprocess aggregation path used under Gunicorn
# -----------------------------------------------------------------------------
def test_metrics_multiprocess_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))

    response = metrics._render_metrics()

    assert response.status_code == 200
    assert response.media_type == metrics.CONTENT_TYPE_LATEST
