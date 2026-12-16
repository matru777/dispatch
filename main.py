import logging
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from psycopg_pool import AsyncConnectionPool, PoolTimeout
from pydantic import BaseModel, Field, TypeAdapter, field_validator
from redis.exceptions import RedisError

import carts
import orders
import restaurants
from cache import (
    DEFAULT_NEGATIVE_TTL,
    DEFAULT_TTL,
    DEFAULT_TTL_JITTER,
    cache_seconds,
    get_or_load,
    invalidate_menu,
    menu_cache_key,
)
from db import connection_options
from redis_client import create_redis_client


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(application: FastAPI):
    async with (
        AsyncConnectionPool(
            kwargs=connection_options(), min_size=2, max_size=10, timeout=5, open=False
        ) as pool,
        AsyncExitStack() as resources,
    ):
        await pool.wait(timeout=5)
        application.state.db_pool = pool
        application.state.cache_ttl = cache_seconds("REDIS_CACHE_TTL_SECONDS", DEFAULT_TTL)
        application.state.cache_negative_ttl = cache_seconds("REDIS_CACHE_NEGATIVE_TTL_SECONDS", DEFAULT_NEGATIVE_TTL)
        application.state.cache_ttl_jitter = cache_seconds("REDIS_CACHE_TTL_JITTER_SECONDS", DEFAULT_TTL_JITTER, minimum=0)

        application.state.redis_client = None
        try:
            client = create_redis_client()
            resources.push_async_callback(client.aclose)
            application.state.redis_client = client
            await client.ping()
        except (RedisError, ValueError):
            logger.warning("Redis is unavailable at startup. Continuing with PostgreSQL.")
        yield


app = FastAPI(title="Dispatch", lifespan=lifespan)


@app.exception_handler(PoolTimeout)
def handle_pool_timeout(_request: Request, _exception: PoolTimeout) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "Database connection unavailable"})


@app.exception_handler(orders.OrderError)
def handle_order_error(_request: Request, error: orders.OrderError) -> JSONResponse:
    status = {"missing": 404, "conflict": 409, "invalid": 422}[error.kind]
    return JSONResponse(status_code=status, content={"detail": str(error)})


class RestaurantResponse(BaseModel):
    id: int
    name: str
    cuisine: str
    is_open: bool
    created_at: datetime


class MenuItemResponse(BaseModel):
    id: int
    restaurant_id: int
    name: str
    price_paise: int
    is_available: bool
    stock: int


RESTAURANT_LIST = TypeAdapter(list[RestaurantResponse])
RESTAURANT = TypeAdapter(RestaurantResponse)
MENU = TypeAdapter(list[MenuItemResponse])


OrderIdInput = Annotated[int, Field(strict=True, gt=0, le=orders.MAX_BIGINT)]
ItemQuantity = Annotated[int, Field(strict=True, gt=0, le=orders.MAX_QUANTITY)]


class OrderItemInput(BaseModel):
    menu_item_id: OrderIdInput
    quantity: ItemQuantity


class OrderCreate(BaseModel):
    customer_id: OrderIdInput
    restaurant_id: OrderIdInput
    items: Annotated[list[OrderItemInput], Field(min_length=1)]

    @field_validator("items")
    @classmethod
    def unique_menu_items(cls, items: list[OrderItemInput]) -> list[OrderItemInput]:
        if len({item.menu_item_id for item in items}) != len(items):
            raise ValueError("Duplicate menu item IDs are not allowed")
        return items


class OrderItemResponse(BaseModel):
    menu_item_id: int
    quantity: int
    unit_price_paise: int


class OrderSummary(BaseModel):
    id: int
    customer_id: int
    restaurant_id: int
    status: orders.OrderStatus
    total_price_paise: int
    created_at: datetime


class OrderResponse(OrderSummary):
    items: list[OrderItemResponse]


class OrderStatusUpdate(BaseModel):
    expected_status: orders.OrderStatus
    status: orders.OrderStatus


class OrderStatusEvent(BaseModel):
    status: orders.OrderStatus
    changed_at: datetime


class CartQuantityUpdate(BaseModel):
    quantity: ItemQuantity


class CartItemResponse(OrderItemResponse):
    name: str


class CartResponse(BaseModel):
    customer_id: int
    restaurant_id: int | None
    items: list[CartItemResponse]
    total_price_paise: int


class CheckoutRequest(BaseModel):
    payment_outcome: carts.PaymentOutcome


class PaymentResponse(BaseModel):
    id: int
    customer_id: int
    order_id: int | None
    amount_paise: int
    status: Literal["SUCCEEDED", "DECLINED"]
    created_at: datetime


class CheckoutResponse(BaseModel):
    order: OrderResponse | None
    payment: PaymentResponse


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/restaurants", response_model=list[RestaurantResponse])
async def list_restaurants(request: Request):
    state = request.app.state
    return await get_or_load(
        state.redis_client, "dispatch:restaurants:list", RESTAURANT_LIST,
        lambda: restaurants.list_restaurants(state.db_pool), ttl=state.cache_ttl,
        jitter=state.cache_ttl_jitter,
    )


@app.get("/restaurants/{restaurant_id}", response_model=RestaurantResponse)
async def get_restaurant(restaurant_id: int, request: Request):
    state = request.app.state
    restaurant = await get_or_load(
        state.redis_client, f"dispatch:restaurants:{restaurant_id}", RESTAURANT,
        lambda: restaurants.get_restaurant(state.db_pool, restaurant_id), ttl=state.cache_ttl,
        negative_ttl=state.cache_negative_ttl, jitter=state.cache_ttl_jitter,
    )
    if restaurant is None:
        raise HTTPException(status_code=404, detail="Restaurant not found")
    return restaurant


@app.get("/restaurants/{restaurant_id}/menu", response_model=list[MenuItemResponse])
async def get_menu(restaurant_id: int, request: Request):
    state = request.app.state
    menu = await get_or_load(
        state.redis_client, menu_cache_key(restaurant_id), MENU,
        lambda: restaurants.get_menu(state.db_pool, restaurant_id), ttl=state.cache_ttl,
        negative_ttl=state.cache_negative_ttl, jitter=state.cache_ttl_jitter,
    )
    if menu is None:
        raise HTTPException(status_code=404, detail="Restaurant not found")
    return menu


@app.post("/orders", response_model=OrderResponse, status_code=201)
async def place_order(order: OrderCreate, request: Request):
    state = request.app.state
    placed = await orders.place_order(
        state.db_pool,
        order.customer_id,
        order.restaurant_id,
        {item.menu_item_id: item.quantity for item in order.items},
    )
    await invalidate_menu(state.redis_client, placed["restaurant_id"])
    return placed


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: int, request: Request):
    order = await orders.get_order(request.app.state.db_pool, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


@app.patch("/orders/{order_id}/status", response_model=OrderSummary)
async def update_order_status(order_id: int, change: OrderStatusUpdate, request: Request):
    state = request.app.state
    order = await orders.transition_order(
        state.db_pool, order_id, change.expected_status, change.status
    )
    if order["status"] == "CANCELLED":
        await invalidate_menu(state.redis_client, order["restaurant_id"])
    return order


@app.get("/orders/{order_id}/history", response_model=list[OrderStatusEvent])
async def get_order_history(order_id: int, request: Request):
    return await orders.get_order_history(request.app.state.db_pool, order_id)


@app.get("/customers/{customer_id}/orders", response_model=list[OrderSummary])
async def list_customer_orders(customer_id: int, request: Request):
    return await orders.list_customer_orders(request.app.state.db_pool, customer_id)


@app.get("/customers/{customer_id}/cart", response_model=CartResponse)
async def get_cart(customer_id: int, request: Request):
    return await carts.get_cart(request.app.state.db_pool, customer_id)


@app.post("/customers/{customer_id}/cart/items", response_model=CartResponse)
async def add_cart_item(customer_id: int, item: OrderItemInput, request: Request):
    return await carts.add_item(request.app.state.db_pool, customer_id, item.menu_item_id, item.quantity)


@app.patch("/customers/{customer_id}/cart/items/{menu_item_id}", response_model=CartResponse)
async def update_cart_item(customer_id: int, menu_item_id: int, change: CartQuantityUpdate, request: Request):
    return await carts.update_quantity(request.app.state.db_pool, customer_id, menu_item_id, change.quantity)


@app.delete("/customers/{customer_id}/cart/items/{menu_item_id}", response_model=CartResponse)
async def remove_cart_item(customer_id: int, menu_item_id: int, request: Request):
    return await carts.remove_item(request.app.state.db_pool, customer_id, menu_item_id)


@app.post(
    "/customers/{customer_id}/cart/checkout", status_code=201, response_model=CheckoutResponse,
    responses={402: {"model": CheckoutResponse, "description": "Simulated payment declined"}},
)
async def checkout_cart(customer_id: int, checkout: CheckoutRequest, request: Request, response: Response):
    state = request.app.state
    result = await carts.checkout(state.db_pool, customer_id, checkout.payment_outcome)
    order = result["order"]
    if order is None:
        response.status_code = 402
    else:
        await invalidate_menu(state.redis_client, order["restaurant_id"])
    return result
