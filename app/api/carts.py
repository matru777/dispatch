from fastapi import APIRouter, Request, Response

from app.core.cache import invalidate_menu
from app.schemas.carts import CartQuantityUpdate, CartResponse, CheckoutRequest, CheckoutResponse
from app.schemas.orders import OrderItemInput
from app.services import carts


router = APIRouter()


@router.get("/customers/{customer_id}/cart", response_model=CartResponse)
async def get_cart(customer_id: int, request: Request):
    return await carts.get_cart(request.app.state.db_pool, customer_id)


@router.post("/customers/{customer_id}/cart/items", response_model=CartResponse)
async def add_cart_item(customer_id: int, item: OrderItemInput, request: Request):
    return await carts.add_item(
        request.app.state.db_pool, customer_id, item.menu_item_id, item.quantity
    )


@router.patch("/customers/{customer_id}/cart/items/{menu_item_id}", response_model=CartResponse)
async def update_cart_item(
    customer_id: int, menu_item_id: int, change: CartQuantityUpdate, request: Request
):
    return await carts.update_quantity(
        request.app.state.db_pool, customer_id, menu_item_id, change.quantity
    )


@router.delete("/customers/{customer_id}/cart/items/{menu_item_id}", response_model=CartResponse)
async def remove_cart_item(customer_id: int, menu_item_id: int, request: Request):
    return await carts.remove_item(request.app.state.db_pool, customer_id, menu_item_id)


@router.post(
    "/customers/{customer_id}/cart/checkout",
    status_code=201,
    response_model=CheckoutResponse,
    responses={402: {"model": CheckoutResponse, "description": "Simulated payment declined"}},
)
async def checkout_cart(
    customer_id: int, checkout: CheckoutRequest, request: Request, response: Response
):
    state = request.app.state
    result = await carts.checkout(state.db_pool, customer_id, checkout.payment_outcome)
    order = result["order"]
    if order is None:
        response.status_code = 402
    else:
        # Invalidate after commit.
        await invalidate_menu(state.redis_client, order["restaurant_id"])
    return result
