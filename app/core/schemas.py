"""Response models shared by the infrastructure endpoints and error handlers."""

from typing import Any

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str = Field(examples=["healthy"])
    service: str = Field(examples=["fastapi-production-template"])
    version: str = Field(examples=["1.0.0"])
    environment: str = Field(examples=["production"])
    checks: dict[str, str] = Field(default_factory=dict)


class ReadinessResponse(BaseModel):
    status: str = Field(examples=["ready"])
    checks: dict[str, str] = Field(default_factory=dict)


class ErrorDetail(BaseModel):
    # Stable, machine-readable identifier; clients should switch on this, not
    # on the human-readable message.
    code: str = Field(examples=["INTERNAL_SERVER_ERROR"])
    message: str = Field(examples=["An unexpected error occurred."])
    request_id: str | None = Field(
        default=None, examples=["b1b2c3d4-5678-90ab-cdef-1234567890ab"]
    )
    # Only used for validation errors: location, message and type per problem.
    details: list[dict[str, Any]] | None = Field(default=None)


class ErrorEnvelope(BaseModel):
    """Every error response has this shape: {"error": {...}}."""

    error: ErrorDetail
