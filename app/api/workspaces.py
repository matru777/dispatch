from fastapi import APIRouter, HTTPException, Request

from app.api.auth_dependencies import Actor
from app.schemas.orders import WorkspaceOrder
from app.services import workspaces


router = APIRouter()


@router.get("/restaurant/orders", response_model=list[WorkspaceOrder])
async def restaurant_orders(request: Request, actor: Actor):
    if actor.role != "RESTAURANT":
        raise HTTPException(403, "Restaurant role required")
    return await workspaces.list_orders(request.app.state.db_pool, restaurant_id=actor.restaurant_id)


@router.get("/delivery-partners/me/assignment", response_model=WorkspaceOrder | None)
async def current_assignment(request: Request, actor: Actor):
    if actor.role != "DELIVERY_PARTNER":
        raise HTTPException(403, "Delivery partner role required")
    orders = await workspaces.list_orders(request.app.state.db_pool, partner_id=actor.delivery_partner_id)
    return orders[0] if orders else None


@router.get("/admin/orders", response_model=list[WorkspaceOrder])
async def admin_orders(request: Request, actor: Actor):
    if actor.role != "ADMIN":
        raise HTTPException(403, "Administrator role required")
    return await workspaces.list_orders(request.app.state.db_pool)
