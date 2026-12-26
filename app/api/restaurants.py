from fastapi import APIRouter, HTTPException, Request
from pydantic import TypeAdapter

from app.core.cache import get_or_load, menu_cache_key
from app.schemas.restaurants import MenuItemResponse, RestaurantResponse
from app.services import restaurants


router = APIRouter()

RESTAURANT_LIST_ADAPTER = TypeAdapter(list[RestaurantResponse])
RESTAURANT_ADAPTER = TypeAdapter(RestaurantResponse)
MENU_ADAPTER = TypeAdapter(list[MenuItemResponse])


@router.get("/restaurants", response_model=list[RestaurantResponse])
async def list_restaurants(request: Request):
    state = request.app.state
    return await get_or_load(
        state.redis_client,
        "dispatch:restaurants:list",
        RESTAURANT_LIST_ADAPTER,
        lambda: restaurants.list_restaurants(state.db_pool),
        ttl=state.cache_ttl,
        jitter=state.cache_ttl_jitter,
    )


@router.get("/restaurants/{restaurant_id}", response_model=RestaurantResponse)
async def get_restaurant(restaurant_id: int, request: Request):
    state = request.app.state
    restaurant = await get_or_load(
        state.redis_client,
        f"dispatch:restaurants:{restaurant_id}",
        RESTAURANT_ADAPTER,
        lambda: restaurants.get_restaurant(state.db_pool, restaurant_id),
        ttl=state.cache_ttl,
        negative_ttl=state.cache_negative_ttl,
        jitter=state.cache_ttl_jitter,
    )
    if restaurant is None:
        raise HTTPException(status_code=404, detail="Restaurant not found")
    return restaurant


@router.get("/restaurants/{restaurant_id}/menu", response_model=list[MenuItemResponse])
async def get_menu(restaurant_id: int, request: Request):
    state = request.app.state
    menu = await get_or_load(
        state.redis_client,
        menu_cache_key(restaurant_id),
        MENU_ADAPTER,
        lambda: restaurants.get_menu(state.db_pool, restaurant_id),
        ttl=state.cache_ttl,
        negative_ttl=state.cache_negative_ttl,
        jitter=state.cache_ttl_jitter,
    )
    if menu is None:
        raise HTTPException(status_code=404, detail="Restaurant not found")
    return menu
