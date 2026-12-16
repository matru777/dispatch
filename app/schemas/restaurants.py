from datetime import datetime

from pydantic import BaseModel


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
