from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter

from app.schemas.orders import MAX_BIGINT, OrderIdInput, OrderStatus


OrderSource = Literal["direct", "checkout"]


class OrderEvent(BaseModel):
    event_id: UUID
    order_id: OrderIdInput
    occurred_at: AwareDatetime
    schema_version: Literal[1]


class OrderPlacedPayload(BaseModel):
    customer_id: OrderIdInput
    restaurant_id: OrderIdInput
    total_price_paise: Annotated[int, Field(strict=True, ge=0, le=MAX_BIGINT)]
    source: OrderSource


class OrderPlacedEvent(OrderEvent):
    event_type: Literal["ORDER_PLACED"] = "ORDER_PLACED"
    payload: OrderPlacedPayload


class OrderStatusChangedPayload(BaseModel):
    previous_status: OrderStatus
    status: OrderStatus


class OrderStatusChangedEvent(OrderEvent):
    event_type: Literal["ORDER_STATUS_CHANGED"] = "ORDER_STATUS_CHANGED"
    payload: OrderStatusChangedPayload


ORDER_EVENT_ADAPTER = TypeAdapter(
    Annotated[OrderPlacedEvent | OrderStatusChangedEvent, Field(discriminator="event_type")]
)
