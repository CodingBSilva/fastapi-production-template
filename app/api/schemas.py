"""Sample request/response models. Replace them with your own."""

from typing import Literal

from pydantic import BaseModel, Field


class ItemRequest(BaseModel):
    # Length limits belong on every user-supplied string: they bound memory use
    # and reject abusive payloads before any business logic runs.
    name: str = Field(min_length=1, max_length=100, examples=["Widget"])
    description: str | None = Field(
        default=None, max_length=500, examples=["A useful tool"]
    )
    # float is fine for a demo. Use decimal.Decimal for real money.
    price: float = Field(gt=0, examples=[29.99])


class ItemResponse(BaseModel):
    id: int = Field(examples=[101])
    name: str
    description: str | None
    price: float
    # A Literal (or an Enum) documents the allowed values in the OpenAPI schema
    # and stops a typo from turning into a new, undocumented status.
    status: Literal["created"] = "created"
