import uuid

import pytest
from fastapi.testclient import TestClient

from app.core import health_router
from app.main import app

client = TestClient(app)
# Unhandled exceptions become 500 responses instead of being re-raised.
crash_client = TestClient(app, raise_server_exceptions=False)


# A route that always fails, added only for the tests so the application does
# not ship a crashing endpoint. It exercises the 500 path, which Starlette
# handles outside the middleware stack.
async def _crash():
    raise RuntimeError("super secret internal detail")


app.add_api_route("/__test__/crash", _crash, methods=["GET"], include_in_schema=False)


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


@pytest.fixture(autouse=True)
def _reset_health_checks():
    health_router.clear_checks()
    yield
    health_router.clear_checks()


# -----------------------------------------------------------------------------
# 1. ROOT & HEALTH PROBES
# -----------------------------------------------------------------------------
def test_read_root():
    response = client.get("/")
    assert response.status_code == 200
    assert response.json()["service"] == "fastapi-production-template"


def test_liveness_probe():
    response = client.get("/livez")
    assert response.status_code == 200
    assert response.json() == {"status": "alive"}


def test_readiness_without_checks_is_ready():
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": {}}


def test_readiness_returns_503_when_a_check_fails():
    async def failing() -> bool:
        return False

    health_router.register_check("database", failing)

    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"database": "failing"},
    }


def test_readiness_returns_503_when_a_check_raises():
    async def exploding() -> bool:
        raise ConnectionError("db down")

    health_router.register_check("database", exploding)

    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "failing"}


def test_readiness_passes_when_checks_are_ok():
    async def healthy() -> bool:
        return True

    health_router.register_check("cache", healthy)

    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": {"cache": "ok"}}


def test_full_health_check():
    response = client.get("/healthz")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["environment"] == "test"
    assert data["service"] == "fastapi-production-template"
    assert data["checks"] == {}


def test_full_health_check_reports_degraded():
    async def failing() -> bool:
        return False

    health_router.register_check("database", failing)

    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "degraded"
    assert response.json()["checks"] == {"database": "failing"}


# -----------------------------------------------------------------------------
# 2. MIDDLEWARE & SECURITY HEADERS
# -----------------------------------------------------------------------------
def test_middleware_headers():
    response = client.get("/livez")
    assert _is_uuid(response.headers["X-Request-ID"])
    assert "X-Process-Time" in response.headers
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert "default-src 'none'" in response.headers["Content-Security-Policy"]


def test_deprecated_and_opt_in_headers_are_absent_by_default():
    response = client.get("/livez")
    assert "X-XSS-Protection" not in response.headers
    assert "Strict-Transport-Security" not in response.headers


def test_docs_are_not_blocked_by_csp():
    response = client.get("/docs")
    assert response.status_code == 200
    assert "Content-Security-Policy" not in response.headers


def test_custom_correlation_id_propagation():
    """A well-formed upstream correlation ID is preserved."""
    custom_id = "upstream-trace-12345"
    response = client.get("/livez", headers={"X-Request-ID": custom_id})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == custom_id


@pytest.mark.parametrize("bad_id", ["x" * 65, "bad id with spaces", "<script>"])
def test_invalid_correlation_id_is_replaced(bad_id):
    response = client.get("/livez", headers={"X-Request-ID": bad_id})
    assert response.headers["X-Request-ID"] != bad_id
    assert _is_uuid(response.headers["X-Request-ID"])


# -----------------------------------------------------------------------------
# 3. ERROR HANDLING
# -----------------------------------------------------------------------------
def test_404_uses_error_envelope_and_security_headers():
    response = client.get("/non-existent-route")
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "NOT_FOUND"
    assert error["request_id"] == response.headers["X-Request-ID"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_unhandled_exception_returns_500_with_headers():
    response = crash_client.get("/__test__/crash")
    assert response.status_code == 500

    error = response.json()["error"]
    assert error["code"] == "INTERNAL_SERVER_ERROR"
    assert "super secret" not in response.text

    # This response is built outside the middleware stack, so the handler must
    # attach the headers itself.
    assert response.headers["X-Request-ID"] == error["request_id"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"


# -----------------------------------------------------------------------------
# 4. CORS
# -----------------------------------------------------------------------------
def test_cors_preflight_from_unknown_origin_is_rejected():
    response = client.options(
        "/items",
        headers={
            "Origin": "http://evil.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers
    # The outer middleware still decorates the rejection.
    assert "X-Request-ID" in response.headers


def test_cors_origin_is_not_reflected_on_simple_requests():
    response = client.get("/livez", headers={"Origin": "http://evil.example"})
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


# -----------------------------------------------------------------------------
# 5. METRICS
# -----------------------------------------------------------------------------
def test_metrics_endpoint_exposes_traffic_but_not_probes():
    # Series only exist once a request has been observed, so generate traffic
    # first (the probe call proves that probes are not counted).
    client.get("/livez")
    client.post("/items", json={"name": "Widget", "price": 1.0})

    response = client.get("/metrics")
    assert response.status_code == 200
    assert "http_requests_total" in response.text
    assert "http_request_duration_seconds" in response.text
    assert 'handler="/items"' in response.text
    assert 'handler="/livez"' not in response.text


# -----------------------------------------------------------------------------
# 6. SAMPLE DOMAIN ENDPOINT (replace with your own)
# -----------------------------------------------------------------------------
def test_create_item_success():
    payload = {"name": "Widget", "description": "Useful tool", "price": 19.99}
    response = client.post("/items", json=payload)
    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "Widget"
    assert data["id"] == 101
    assert data["status"] == "created"


def test_create_item_validation_error():
    response = client.post("/items", json={"name": "Widget", "price": -5.0})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["request_id"] == response.headers["X-Request-ID"]
    assert all(set(item) == {"loc", "msg", "type"} for item in error["details"])


@pytest.mark.parametrize("name", ["", "x" * 101])
def test_create_item_rejects_bad_names(name):
    response = client.post("/items", json={"name": name, "price": 5.0})
    assert response.status_code == 422


def test_create_item_missing_required_fields():
    response = client.post("/items", json={"name": "Incomplete Widget"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize(("length", "expected"), [(500, 201), (501, 422)])
def test_create_item_description_length_limit(length, expected):
    payload = {"name": "Widget", "description": "x" * length, "price": 1.0}
    assert client.post("/items", json=payload).status_code == expected
