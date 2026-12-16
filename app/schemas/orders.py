from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field, field_validator

from app.services.orders import MAX_BIGINT, MAX_QUANTITY, OrderStatus


OrderIdInput = Annotated[int, Field(strict=True, gt=0, le=MAX_BIGINT)]
ItemQuantity = Annotated[int, Field(strict=True, gt=0, le=MAX_QUANTITY)]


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
    status: OrderStatus
    total_price_paise: int
    created_at: datetime


class OrderResponse(OrderSummary):
    items: list[OrderItemResponse]


class OrderStatusUpdate(BaseModel):
    expected_status: OrderStatus
    status: OrderStatus


class OrderStatusEvent(BaseModel):
    status: OrderStatus
    changed_at: datetime
