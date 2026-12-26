from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.schemas.orders import ItemQuantity, OrderItemResponse, OrderResponse

PaymentOutcome = Literal["SUCCESS", "FAILURE"]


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
    payment_outcome: PaymentOutcome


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
