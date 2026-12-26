from datetime import datetime

from pydantic import BaseModel


class AssignmentResponse(BaseModel):
    order_id: int
    partner_id: int
    assigned_at: datetime
    completed_at: datetime | None
