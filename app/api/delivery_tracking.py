import asyncio
import logging
import time
from contextlib import suppress
from ipaddress import ip_address
from typing import Annotated
from urllib.parse import urlsplit

from anyio import CancelScope
from fastapi import APIRouter, HTTPException, Path, Request, Response, WebSocket, WebSocketDisconnect
from psycopg import OperationalError
from psycopg_pool import PoolTimeout
from redis.exceptions import RedisError
from starlette.requests import HTTPConnection

from app.api.auth_dependencies import Actor, customer_identity, resolve_account, unauthorized
from app.core.auth import issue_token
from app.core.observability import TRACKING_ACTIVE, TRACKING_FAILURES
from app.core.tracking_pubsub import subscribe_to_tracking
from app.schemas.delivery_tracking import TrackingSnapshot
from app.schemas.orders import MAX_BIGINT
from app.services.delivery_tracking import read_tracking
from app.services.orders import get_order_parties


logger = logging.getLogger(__name__)
router = APIRouter()
OrderId = Annotated[int, Path(gt=0, le=MAX_BIGINT)]
TRACKING_PATH = "/orders/{order_id}/tracking"
TRACKING_COOKIE = "dispatch_tracking"


def tracking_allowed(connection: HTTPConnection) -> bool:
    if connection.client is None:
        return False
    try:
        if not ip_address(connection.client.host).is_loopback:
            return False
        if connection.url.hostname not in {"localhost", "127.0.0.1", "::1"}:
            return False
        origin = connection.headers.get("origin")
        if origin is None:
            return True
        parsed = urlsplit(origin)
        scheme = "https" if connection.url.scheme in {"https", "wss"} else "http"
        return parsed.scheme == scheme and parsed.netloc.lower() == connection.url.netloc.lower()
    except ValueError:
        return False


def require_local_tracking(connection: HTTPConnection) -> None:
    if not connection.app.state.delivery_tracking_enabled:
        raise HTTPException(status_code=404, detail="Delivery tracking is disabled")
    if not tracking_allowed(connection):
        raise HTTPException(status_code=403, detail="Delivery tracking requires a local connection")


async def require_tracking_owner(connection: HTTPConnection, order_id: int, actor) -> None:
    customer_id = customer_identity(actor)
    order = await get_order_parties(connection.app.state.db_pool, order_id)
    if order is None or order["customer_id"] != customer_id:
        raise HTTPException(404, "Order not found")


@router.get(TRACKING_PATH, response_model=TrackingSnapshot)
async def get_tracking(order_id: OrderId, request: Request, response: Response, actor: Actor):
    require_local_tracking(request)
    await require_tracking_owner(request, order_id, actor)
    tracking = await read_tracking(request.app.state.db_pool, order_id)
    if tracking is None:
        raise HTTPException(status_code=404, detail="Order not found")
    if tracking["partner_id"] is None:
        raise HTTPException(status_code=409, detail="Order has no active delivery assignment")
    response.headers["Cache-Control"] = "no-store"
    return tracking


@router.post(TRACKING_PATH + "/session", status_code=204)
async def create_tracking_session(order_id: OrderId, request: Request, actor: Actor):
    require_local_tracking(request)
    await require_tracking_owner(request, order_id, actor)
    token, ttl = issue_token(
        request.app.state.auth, actor.id, tracking_order_id=order_id, access_expires=actor.expires_at,
    )
    if ttl <= 0:
        raise unauthorized()
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    response.set_cookie(
        TRACKING_COOKIE, token, max_age=ttl, path=f"/orders/{order_id}/tracking",
        httponly=True, samesite="strict", secure=request.url.scheme == "https",
    )
    return response


async def send_tracking(websocket: WebSocket, message: dict) -> None:
    async with asyncio.timeout(2):
        await websocket.send_json(message)


async def stream_tracking(websocket: WebSocket, order_id: int) -> None:
    state = websocket.app.state
    async with subscribe_to_tracking(state.redis_client, order_id) as subscription:
        tracking = await read_tracking(state.db_pool, order_id)
        if tracking is None:
            await websocket.close(code=4404, reason="Order not found")
            return
        if tracking["partner_id"] is None:
            await websocket.close(code=4409, reason="Order has no active delivery assignment")
            return
        latest = TrackingSnapshot.model_validate(tracking)
        await send_tracking(websocket, {"type": "snapshot", "tracking": latest.model_dump(mode="json")})

        while True:
            interval = state.delivery_tracking_refresh_seconds
            if subscription is None:
                await asyncio.sleep(interval)
            else:
                try:
                    await subscription.get_message(ignore_subscribe_messages=True, timeout=interval)
                except (RedisError, TimeoutError) as error:
                    TRACKING_FAILURES.labels("receive").inc()
                    logger.warning("Tracking stream using database polling for order %s (%s)",
                                   order_id, type(error).__name__)
                    await subscription.aclose()
                    subscription = None

            tracking = await read_tracking(state.db_pool, order_id)
            if tracking is None or tracking["partner_id"] is None:
                await send_tracking(websocket, {
                    "type": "ended", "order_id": order_id,
                    "order_status": tracking["order_status"] if tracking else None,
                })
                await websocket.close(code=1000)
                return
            current = TrackingSnapshot.model_validate(tracking)
            if current.location_version >= latest.location_version and current != latest:
                await send_tracking(websocket, {"type": "update", "tracking": current.model_dump(mode="json")})
                latest = current


async def wait_for_disconnect(websocket: WebSocket) -> None:
    while (await websocket.receive())["type"] != "websocket.disconnect":
        pass


@router.websocket(TRACKING_PATH)
async def track_delivery(websocket: WebSocket, order_id: OrderId):
    if not websocket.app.state.delivery_tracking_enabled or not tracking_allowed(websocket):
        await websocket.close(code=1008)
        return
    try:
        actor = await resolve_account(websocket, websocket.cookies.get(TRACKING_COOKIE), tracking_order_id=order_id)
        await require_tracking_owner(websocket, order_id, actor)
    except HTTPException as error:
        await websocket.close(code={401: 4401, 403: 4403, 404: 4404}[error.status_code])
        return
    except (PoolTimeout, OperationalError):
        TRACKING_FAILURES.labels("database").inc()
        await websocket.close(code=1013)
        return
    await websocket.accept()
    TRACKING_ACTIVE.inc()
    tasks = (
        asyncio.create_task(stream_tracking(websocket, order_id)),
        asyncio.create_task(wait_for_disconnect(websocket)),
    )
    expired = False
    try:
        done, _ = await asyncio.wait(
            tasks, timeout=max(0, actor.expires_at - time.time()), return_when=asyncio.FIRST_COMPLETED,
        )
        expired = not done
        for task in done:
            if not task.cancelled():
                task.result()
    except (PoolTimeout, OperationalError, TimeoutError):
        TRACKING_FAILURES.labels("database_or_send_timeout").inc()
        with suppress(WebSocketDisconnect, OSError, TimeoutError):
            async with asyncio.timeout(1):
                await websocket.close(code=1013)
    except (WebSocketDisconnect, OSError):
        pass
    finally:
        for task in tasks:
            task.cancel()
        with CancelScope(shield=True):
            await asyncio.gather(*tasks, return_exceptions=True)
        TRACKING_ACTIVE.dec()
    if expired:
        with suppress(WebSocketDisconnect, OSError, TimeoutError):
            async with asyncio.timeout(1):
                await websocket.close(code=4401, reason="Tracking session expired")
