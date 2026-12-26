from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator

MAX_BIGINT = 2**63 - 1
MAX_QUANTITY = 2**31 - 1
OrderStatus = Literal[
    "PLACED", "ACCEPTED", "PREPARING", "READY", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"
]
OrderIdInput = Annotated[int, Field(strict=True, gt=0, le=MAX_BIGINT)]
ItemQuantity = Annotated[int, Field(strict=True, gt=0, le=MAX_QUANTITY)]


class OrderItemInput(BaseModel):
    menu_item_id: OrderIdInput
    quantity: ItemQuantity


class OrderCreate(BaseModel):
    customer_id: OrderIdInput | None = None
    restaurant_id: OrderIdInput
    items: Annotated[list[OrderItemInput], Field(min_length=1)]

    @field_validator("items")
    @classmethod
    def unique_menu_items(cls, items: list[OrderItemInput]) -> list[OrderItemInput]:
        menu_item_ids = {item.menu_item_id for item in items}
        if len(menu_item_ids) != len(items):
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


class WorkspaceItem(OrderItemResponse):
    name: str


class WorkspaceOrder(BaseModel):
    id: int
    status: OrderStatus
    total_price_paise: int
    created_at: datetime
    restaurant_name: str
    pickup_latitude: float | None
    pickup_longitude: float | None
    partner_name: str | None
    assigned_at: datetime | None
    completed_at: datetime | None
    items: list[WorkspaceItem]
