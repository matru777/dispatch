from fastapi import APIRouter, Request, Response

from app.api import IdempotencyKey
from app.api.auth_dependencies import CartCustomer
from app.core.cache import invalidate_menu
from app.core.idempotency import CREATED, SavedResponse
from app.schemas.carts import CartQuantityUpdate, CartResponse, CheckoutRequest, CheckoutResponse
from app.schemas.orders import OrderItemInput
from app.services import carts


router = APIRouter()


@router.get("/customers/{customer_id}/cart", response_model=CartResponse)
async def get_cart(customer_id: CartCustomer, request: Request):
    return await carts.get_cart(request.app.state.db_pool, customer_id)


@router.post("/customers/{customer_id}/cart/items", response_model=CartResponse)
async def add_cart_item(customer_id: CartCustomer, item: OrderItemInput, request: Request):
    return await carts.add_item(
        request.app.state.db_pool, customer_id, item.menu_item_id, item.quantity
    )


@router.patch("/customers/{customer_id}/cart/items/{menu_item_id}", response_model=CartResponse)
async def update_cart_item(
    customer_id: CartCustomer, menu_item_id: int, change: CartQuantityUpdate, request: Request
):
    return await carts.update_quantity(
        request.app.state.db_pool, customer_id, menu_item_id, change.quantity
    )


@router.delete("/customers/{customer_id}/cart/items/{menu_item_id}", response_model=CartResponse)
async def remove_cart_item(customer_id: CartCustomer, menu_item_id: int, request: Request):
    return await carts.remove_item(request.app.state.db_pool, customer_id, menu_item_id)


@router.post(
    "/customers/{customer_id}/cart/checkout",
    status_code=CREATED,
    response_model=CheckoutResponse,
    responses={402: {"model": CheckoutResponse, "description": "Simulated payment declined"}},
)
async def checkout_cart(
    customer_id: CartCustomer, checkout: CheckoutRequest, request: Request, response: Response,
    idempotency_key: IdempotencyKey = None,
):
    state = request.app.state
    result = await carts.checkout(
        state.db_pool, customer_id, checkout.payment_outcome,
        events_enabled=state.order_events_enabled, idempotency_key=idempotency_key,
    )
    if isinstance(result, SavedResponse):
        response.status_code = result.status
        return result.body

    order = result["order"]
    if order is None:
        response.status_code = 402
        return result

    # Invalidate after commit.
    await invalidate_menu(state.redis_client, order["restaurant_id"])
    return result
