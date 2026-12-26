from datetime import datetime
from math import isfinite
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


ClientAvailability = Literal["OFFLINE", "AVAILABLE"]
PartnerAvailability = Literal["OFFLINE", "AVAILABLE", "BUSY"]


class PartnerCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150, pattern=r"^[^\x00]+$")
    ]


class AvailabilityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    availability: ClientAvailability


class LocationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Match Redis GEO bounds.
    latitude: Annotated[float, Field(strict=True, ge=-85.05112878, le=85.05112878)]
    longitude: Annotated[float, Field(strict=True, ge=-180, le=180)]

    @model_validator(mode="before")
    @classmethod
    def reject_nonfinite_coordinates(cls, data):
        # Keep invalid input JSON-serializable in FastAPI's 422 response.
        if isinstance(data, dict):
            for field in ("latitude", "longitude"):
                value = data.get(field)
                if isinstance(value, float) and not isfinite(value):
                    data = {**data, field: None}
        return data


class PartnerResponse(BaseModel):
    id: int
    name: str
    availability: PartnerAvailability
    latitude: float | None
    longitude: float | None
    location_updated_at: datetime | None
