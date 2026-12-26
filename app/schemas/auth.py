from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, StringConstraints


Role = Literal["CUSTOMER", "RESTAURANT", "DELIVERY_PARTNER", "ADMIN"]


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Annotated[EmailStr, Field(max_length=254)]
    password: Annotated[SecretStr, Field(min_length=1, max_length=128)]


class CustomerRegistration(LoginRequest):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150, pattern=r"^[^\x00]+$")]
    password: Annotated[SecretStr, Field(min_length=12, max_length=128)]


class AccountResponse(BaseModel):
    id: UUID
    role: Role
    customer_id: int | None
    restaurant_id: int | None
    delivery_partner_id: int | None


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    account: AccountResponse
