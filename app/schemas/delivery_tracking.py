from datetime import datetime

from pydantic import BaseModel

from app.schemas.orders import OrderStatus


class TrackingSnapshot(BaseModel):
    order_id: int
    order_status: OrderStatus
    partner_id: int
    latitude: float | None
    longitude: float | None
    location_updated_at: datetime | None
    location_version: int
