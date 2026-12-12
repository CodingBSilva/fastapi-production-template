"""Sample domain endpoint. Replace it with your own routers."""

from fastapi import APIRouter, status

from app.api.schemas import ItemRequest, ItemResponse

router = APIRouter(prefix="/items", tags=["Items Domain API"])


# The path is "" and not "/": with a router prefix, "/" would make the endpoint
# "/items/" and a request to "/items" would be redirected instead of served.
@router.post("", response_model=ItemResponse, status_code=status.HTTP_201_CREATED)
async def create_item(payload: ItemRequest) -> ItemResponse:
    """
    Sample domain endpoint demonstrating business logic routing.

    It stores nothing and always returns id 101. Call your service or database
    here instead.
    """
    return ItemResponse(
        id=101,
        name=payload.name,
        description=payload.description,
        price=payload.price,
        status="created",
    )
