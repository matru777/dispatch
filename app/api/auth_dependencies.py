import time
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.requests import HTTPConnection

from app.core.auth import read_token
from app.schemas.auth import AccountResponse
from app.services.accounts import find_account


bearer = HTTPBearer(auto_error=False)


class AuthenticatedAccount(AccountResponse):
    expires_at: int


def unauthorized(detail: str = "Invalid or missing access token") -> HTTPException:
    return HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})


async def resolve_account(
    connection: HTTPConnection, token: str | None, *, tracking_order_id: int | None = None,
) -> AuthenticatedAccount:
    if token is None:
        raise unauthorized()
    state = connection.app.state
    try:
        account_id, expiration = read_token(state.auth, token, tracking_order_id=tracking_order_id)
    except (jwt.InvalidTokenError, ValueError, TypeError):
        raise unauthorized() from None
    account = await find_account(state.db_pool, account_id)
    if account is None or expiration <= time.time():
        raise unauthorized()
    return AuthenticatedAccount(**account, expires_at=expiration)


async def current_account(
    request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> AuthenticatedAccount:
    return await resolve_account(request, credentials.credentials if credentials else None)


Actor = Annotated[AuthenticatedAccount, Depends(current_account)]


def require_admin(actor: Actor) -> None:
    if actor.role != "ADMIN":
        raise HTTPException(403, "Administrator role required")


def customer_identity(actor: AuthenticatedAccount, provided_id: int | None = None) -> int:
    if actor.role != "CUSTOMER" or (provided_id is not None and actor.customer_id != provided_id):
        raise HTTPException(403, "Customer identity does not match this request")
    return actor.customer_id


def cart_customer(customer_id: int, actor: Actor) -> int:
    return customer_identity(actor, customer_id)


CartCustomer = Annotated[int, Depends(cart_customer)]
