"""
Proves two properties of the error handling that are easy to assume:

1. A validation error always serializes to JSON, even when a custom validator
   fails (Pydantic then keeps the raw exception object in the error context,
   which is not JSON-serializable), and the submitted input is not echoed back.
2. The request ID of one request never shows up in another request.
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, field_validator

from app.core.logging import request_id_var
from app.main import app

client = TestClient(app)


class _Guarded(BaseModel):
    token: str

    @field_validator("token")
    @classmethod
    def _must_start_with_prefix(cls, value: str) -> str:
        if not value.startswith("tok_"):
            # The usual way custom validators fail. Pydantic stores this
            # exception object in the error's `ctx`, which cannot be turned
            # into JSON, so the handler must not pass `ctx` through.
            raise ValueError("token must start with tok_")
        return value


async def _guarded(payload: _Guarded) -> dict[str, str]:
    return {"token": payload.token}


async def _whoami() -> dict[str, str | None]:
    return {"request_id": request_id_var.get()}


# Test-only routes, registered on the shared app like the crash route in
# test_main.py. They never ship, because the tests are not part of the image.
app.add_api_route(
    "/__test__/guarded", _guarded, methods=["POST"], include_in_schema=False
)
app.add_api_route("/__test__/whoami", _whoami, methods=["GET"], include_in_schema=False)


# -----------------------------------------------------------------------------
# 422 responses are JSON-safe and do not echo input
# -----------------------------------------------------------------------------
def test_custom_validator_failure_returns_json_safe_422():
    response = client.post("/__test__/guarded", json={"token": "bad-value"})

    assert response.status_code == 422
    error = response.json()["error"]  # parses: the body really is valid JSON
    assert error["code"] == "VALIDATION_ERROR"
    assert error["details"] == [
        {
            "loc": ["body", "token"],
            "msg": "Value error, token must start with tok_",
            "type": "value_error",
        }
    ]


def test_validation_error_does_not_echo_the_submitted_value():
    secret = "SECRET-VALUE-123"

    wrong_type = client.post("/items", json={"name": "Widget", "price": secret})
    custom = client.post("/__test__/guarded", json={"token": secret})

    for response in (wrong_type, custom):
        assert response.status_code == 422
        assert secret not in response.text


# -----------------------------------------------------------------------------
# Request IDs stay with their own request
# -----------------------------------------------------------------------------
def test_request_ids_do_not_leak_between_requests():
    seen = []
    for number in range(5):
        sent = f"trace-{number}"
        response = client.get("/__test__/whoami", headers={"X-Request-ID": sent})
        assert response.json() == {"request_id": sent}
        assert response.headers["X-Request-ID"] == sent
        seen.append(sent)

    # A request without a header gets a fresh ID, not the previous request's.
    response = client.get("/__test__/whoami")
    fresh = response.json()["request_id"]
    assert fresh not in seen
    assert str(uuid.UUID(fresh)) == fresh


@pytest.mark.parametrize("path", ["/__test__/whoami", "/livez", "/nope"])
def test_every_response_reports_the_id_the_handler_saw(path):
    response = client.get(path, headers={"X-Request-ID": "consistency-check"})
    assert response.headers["X-Request-ID"] == "consistency-check"
