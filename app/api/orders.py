from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response

from app.api import IdempotencyKey
from app.api.auth_dependencies import Actor, CartCustomer, customer_identity, require_admin
from app.core.cache import invalidate_menu
from app.core.idempotency import CREATED, SavedResponse
from app.core.tracking_pubsub import publish_tracking_change
from app.schemas.delivery_assignments import AssignmentResponse
from app.schemas.orders import (
    MAX_BIGINT,
    OrderCreate,
    OrderResponse,
    OrderStatusEvent,
    OrderStatusUpdate,
    OrderSummary,
)
from app.services import delivery_assignments, orders


router = APIRouter()


async def require_order_access(order_id: int, request: Request, actor: Actor):
    parties = await orders.get_order_parties(request.app.state.db_pool, order_id)
    if parties is not None and (
        actor.role == "ADMIN"
        or (actor.role == "CUSTOMER" and actor.customer_id == parties["customer_id"])
        or (actor.role == "RESTAURANT" and actor.restaurant_id == parties["restaurant_id"])
        or (actor.role == "DELIVERY_PARTNER" and actor.delivery_partner_id == parties["partner_id"])
    ):
        return
    raise HTTPException(404, "Order not found")


@router.post("/orders", response_model=OrderResponse, status_code=CREATED)
async def place_order(
    order: OrderCreate, request: Request, response: Response, actor: Actor,
    idempotency_key: IdempotencyKey = None,
):
    state = request.app.state
    quantities = {item.menu_item_id: item.quantity for item in order.items}
    placed_order = await orders.place_order(
        state.db_pool,
        customer_identity(actor, order.customer_id),
        order.restaurant_id,
        quantities,
        events_enabled=state.order_events_enabled,
        idempotency_key=idempotency_key,
    )
    if isinstance(placed_order, SavedResponse):
        response.status_code = placed_order.status
        return placed_order.body

    # Invalidate after commit.
    await invalidate_menu(state.redis_client, placed_order["restaurant_id"])
    return placed_order


@router.get("/orders/{order_id}", response_model=OrderResponse, dependencies=[Depends(require_order_access)])
async def get_order(order_id: int, request: Request):
    order = await orders.get_order(request.app.state.db_pool, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


@router.patch("/orders/{order_id}/status", response_model=OrderSummary)
async def update_order_status(order_id: int, change: OrderStatusUpdate, request: Request, actor: Actor):
    state = request.app.state
    if change.status in {"OUT_FOR_DELIVERY", "DELIVERED"}:
        allowed = actor.role == "DELIVERY_PARTNER"
    elif actor.role == "RESTAURANT":
        allowed = change.status in {"ACCEPTED", "PREPARING", "READY", "CANCELLED"}
    else:
        allowed = actor.role == "CUSTOMER" and change.status == "CANCELLED"
    if not allowed:
        raise HTTPException(403, "Role cannot perform this order transition")
    await require_order_access(order_id, request, actor)
    order = await orders.transition_order(
        state.db_pool, order_id, change.expected_status, change.status,
        events_enabled=state.order_events_enabled,
    )
    if order["status"] == "CANCELLED":
        # Invalidate after commit.
        await invalidate_menu(state.redis_client, order["restaurant_id"])
    if state.delivery_tracking_enabled and order["status"] in {"OUT_FOR_DELIVERY", "DELIVERED"}:
        await publish_tracking_change(state.redis_client, order_id)
    return order


@router.get("/orders/{order_id}/history", response_model=list[OrderStatusEvent],
            dependencies=[Depends(require_order_access)])
async def get_order_history(order_id: int, request: Request):
    return await orders.get_order_history(request.app.state.db_pool, order_id)


@router.post("/orders/{order_id}/assignment", response_model=AssignmentResponse, status_code=201,
             dependencies=[Depends(require_admin)])
async def assign_order(order_id: Annotated[int, Path(gt=0, le=MAX_BIGINT)], request: Request):
    state = request.app.state
    try:
        return await delivery_assignments.assign_order(
            state.db_pool, state.redis_client, order_id, state.delivery_location_freshness,
        )
    except delivery_assignments.AssignmentError as error:
        raise HTTPException(status_code=error.status, detail=str(error)) from None


@router.get("/customers/{customer_id}/orders", response_model=list[OrderSummary])
async def list_customer_orders(customer_id: CartCustomer, request: Request):
    return await orders.list_customer_orders(request.app.state.db_pool, customer_id)
