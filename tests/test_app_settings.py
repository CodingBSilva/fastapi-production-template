"""
Behavior that depends on configuration, tested on apps built from Settings.

Each test builds its own app with create_app(Settings(...)), so a configuration
(docs off, HSTS on, an allowed origin) never leaks into the shared app used by
the other tests.
"""

import logging

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import MutableHeaders

from app.core.config import Settings
from app.core.middleware import apply_security_headers, docs_paths, route_path
from app.main import create_app

ORIGIN = "https://app.example.com"


def _settings(**overrides: object) -> Settings:
    # _env_file=None ignores any developer .env. Metrics are off because
    # Prometheus metrics live in a process-wide registry and cannot be
    # registered a second time.
    values = {"ENVIRONMENT": "test", "ENABLE_METRICS": False, **overrides}
    return Settings(_env_file=None, **values)


def _client(**overrides: object) -> TestClient:
    return TestClient(create_app(_settings(**overrides)))


# -----------------------------------------------------------------------------
# The settings an app was built with are the ones it uses
# -----------------------------------------------------------------------------
def test_healthz_reports_the_settings_the_app_was_built_with():
    client = _client(APP_NAME="custom-service", APP_VERSION="9.9.9", ENVIRONMENT="qa")

    data = client.get("/healthz").json()

    assert data["service"] == "custom-service"
    assert data["version"] == "9.9.9"
    assert data["environment"] == "qa"


def test_metrics_endpoint_is_absent_when_disabled():
    assert _client().get("/metrics").status_code == 404


# -----------------------------------------------------------------------------
# Docs on and off, and which paths get the relaxed CSP
# -----------------------------------------------------------------------------
def test_docs_can_be_disabled():
    client = _client(ENABLE_DOCS=False)

    for path in ("/docs", "/redoc", "/openapi.json"):
        response = client.get(path)
        assert response.status_code == 404
        # With no docs pages to serve, nothing is exempt from the strict CSP.
        assert "default-src 'none'" in response.headers["Content-Security-Policy"]


def test_csp_exemption_covers_only_the_docs_pages():
    app = create_app(_settings())

    async def listing() -> dict[str, bool]:
        return {"ok": True}

    # An application route that merely ends in "/docs" must keep the strict CSP.
    app.add_api_route("/projects/1/docs", listing, methods=["GET"])
    client = TestClient(app)

    assert "Content-Security-Policy" not in client.get("/docs").headers
    assert "Content-Security-Policy" in client.get("/projects/1/docs").headers


@pytest.mark.parametrize(
    ("path", "gets_csp"),
    [
        ("/docs", False),
        ("/docs/", False),
        ("/redoc", False),
        ("/docs/oauth2-redirect", False),
        ("/", True),
        ("/projects/1/docs", True),
        ("/documents", True),
    ],
)
def test_security_headers_exempt_only_the_relaxed_paths(path, gets_csp):
    headers = MutableHeaders(raw=[])

    apply_security_headers(headers, path, False, docs_paths(True))

    assert ("content-security-policy" in headers) is gets_csp


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        ({"path": "/docs", "root_path": ""}, "/docs"),
        # The proxy forwards the prefix ...
        ({"path": "/api/docs", "root_path": "/api"}, "/docs"),
        # ... or strips it: both must map to the same route.
        ({"path": "/docs", "root_path": "/api"}, "/docs"),
        ({"path": "/api", "root_path": "/api"}, "/"),
        # A prefix match without a boundary would turn this into "ary/docs".
        ({"path": "/apiary/docs", "root_path": "/api"}, "/apiary/docs"),
    ],
)
def test_route_path_is_relative_to_the_root_path(scope, expected):
    assert route_path(scope) == expected


# -----------------------------------------------------------------------------
# HSTS, on a normal response and on a 500
# -----------------------------------------------------------------------------
def test_hsts_is_sent_on_normal_and_500_responses_when_enabled():
    app = create_app(_settings(ENABLE_HSTS=True))

    async def crash() -> None:
        raise RuntimeError("boom")

    app.add_api_route("/crash", crash, methods=["GET"])
    client = TestClient(app, raise_server_exceptions=False)

    assert client.get("/livez").headers["Strict-Transport-Security"] == (
        "max-age=31536000"
    )
    response = client.get("/crash")
    assert response.status_code == 500
    # The 500 handler runs outside the middleware, so it reads the app's own
    # settings to decide on the header.
    assert response.headers["Strict-Transport-Security"] == "max-age=31536000"


# -----------------------------------------------------------------------------
# CORS with an allowed origin
# -----------------------------------------------------------------------------
def test_allowed_origin_can_preflight_and_read_the_request_id():
    client = _client(ALLOWED_ORIGINS=ORIGIN)

    preflight = client.options(
        "/items",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type, x-request-id",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == ORIGIN
    assert "POST" in preflight.headers["access-control-allow-methods"]

    actual = client.get("/livez", headers={"Origin": ORIGIN})
    assert actual.headers["access-control-allow-origin"] == ORIGIN
    # Without this header, browser code could not read the request ID.
    assert "X-Request-ID" in actual.headers["access-control-expose-headers"]


@pytest.mark.parametrize(
    ("method", "request_headers"),
    [("TRACE", "content-type"), ("POST", "x-not-allowed")],
)
def test_preflight_outside_the_allowlists_is_rejected(method, request_headers):
    client = _client(ALLOWED_ORIGINS=ORIGIN)

    response = client.options(
        "/items",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": request_headers,
        },
    )

    assert response.status_code == 400


def test_other_origins_stay_blocked_when_one_is_allowed():
    client = _client(ALLOWED_ORIGINS=ORIGIN)

    response = client.get("/livez", headers={"Origin": "https://evil.example"})

    assert "access-control-allow-origin" not in response.headers


# -----------------------------------------------------------------------------
# Startup warnings for risky settings
# -----------------------------------------------------------------------------
def test_warns_when_docs_are_enabled_in_production(caplog):
    with caplog.at_level(logging.WARNING, logger="app.main"):
        create_app(_settings(ENVIRONMENT="production", ENABLE_DOCS=True))

    assert "ENABLE_DOCS=false" in caplog.text


def test_no_docs_warning_when_docs_are_off_or_not_production(caplog):
    with caplog.at_level(logging.WARNING, logger="app.main"):
        create_app(_settings(ENVIRONMENT="production", ENABLE_DOCS=False))
        create_app(_settings(ENVIRONMENT="staging", ENABLE_DOCS=True))

    assert "ENABLE_DOCS" not in caplog.text


def test_warns_about_a_wildcard_origin(caplog):
    with caplog.at_level(logging.WARNING, logger="app.main"):
        create_app(_settings(ALLOWED_ORIGINS="*"))

    assert "ALLOWED_ORIGINS contains '*'" in caplog.text
