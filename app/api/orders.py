from fastapi import APIRouter, HTTPException, Request

from app.core.cache import invalidate_menu
from app.schemas.orders import OrderCreate, OrderResponse, OrderStatusEvent, OrderStatusUpdate, OrderSummary
from app.services import orders


router = APIRouter()


@router.post("/orders", response_model=OrderResponse, status_code=201)
async def place_order(order: OrderCreate, request: Request):
    state = request.app.state
    quantities = {item.menu_item_id: item.quantity for item in order.items}
    placed = await orders.place_order(
        state.db_pool,
        order.customer_id,
        order.restaurant_id,
        quantities,
    )
    # Invalidate after commit.
    await invalidate_menu(state.redis_client, placed["restaurant_id"])
    return placed


@router.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: int, request: Request):
    order = await orders.get_order(request.app.state.db_pool, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


@router.patch("/orders/{order_id}/status", response_model=OrderSummary)
async def update_order_status(order_id: int, change: OrderStatusUpdate, request: Request):
    state = request.app.state
    order = await orders.transition_order(
        state.db_pool, order_id, change.expected_status, change.status
    )
    if order["status"] == "CANCELLED":
        # Refresh stock after commit.
        await invalidate_menu(state.redis_client, order["restaurant_id"])
    return order


@router.get("/orders/{order_id}/history", response_model=list[OrderStatusEvent])
async def get_order_history(order_id: int, request: Request):
    return await orders.get_order_history(request.app.state.db_pool, order_id)


@router.get("/customers/{customer_id}/orders", response_model=list[OrderSummary])
async def list_customer_orders(customer_id: int, request: Request):
    return await orders.list_customer_orders(request.app.state.db_pool, customer_id)
