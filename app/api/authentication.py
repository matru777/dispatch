from hashlib import sha256
from math import ceil

from anyio import to_thread
from fastapi import APIRouter, HTTPException, Request, Response
from psycopg.errors import UniqueViolation
from redis.exceptions import RedisError

from app.api.auth_dependencies import unauthorized
from app.core.auth import PASSWORD_HASHER, issue_token, verify_password
from app.core.observability import RATE_LIMIT
from app.core.rate_limit import RateLimitSettings, consume_token
from app.schemas.auth import AccountResponse, CustomerRegistration, LoginRequest, LoginResponse
from app.services.accounts import find_login, register_customer


router = APIRouter(prefix="/auth", tags=["authentication"])
IP_LIMIT = RateLimitSettings(10, 10 / 60, 60_000)
ACCOUNT_LIMIT = RateLimitSettings(5, 5 / 60, 60_000)


async def check_attempt(request: Request, email: str | None = None) -> None:
    redis = request.app.state.redis_client
    if redis is None or request.client is None:
        RATE_LIMIT.labels("auth", "unavailable").inc()
        raise HTTPException(503, "Authentication temporarily unavailable")
    budgets = [(f"ip:{request.client.host}", IP_LIMIT)]
    if email is not None:
        budgets.append((f"email:{sha256(email.encode()).hexdigest()}", ACCOUNT_LIMIT))
    try:
        for subject, settings in budgets:
            allowed, retry_ms = await consume_token(redis, subject, settings, namespace="auth")
            if not allowed:
                RATE_LIMIT.labels("auth", "rejected").inc()
                raise HTTPException(429, "Too many authentication attempts",
                                    headers={"Retry-After": str(max(1, ceil(retry_ms / 1000)))})
    except RedisError:
        RATE_LIMIT.labels("auth", "unavailable").inc()
        raise HTTPException(503, "Authentication temporarily unavailable") from None
    RATE_LIMIT.labels("auth", "admitted").inc()


@router.post("/register", response_model=AccountResponse, status_code=201)
async def register(body: CustomerRegistration, request: Request):
    state = request.app.state
    await check_attempt(request)
    encoded = await to_thread.run_sync(
        PASSWORD_HASHER.hash, body.password.get_secret_value(), limiter=state.auth_hash_limiter,
    )
    try:
        return await register_customer(state.db_pool, body.name, body.email.lower(), encoded)
    except UniqueViolation:
        raise HTTPException(409, "An account cannot be created for this email") from None


@router.post("/login", response_model=LoginResponse)
async def login(body: LoginRequest, request: Request, response: Response):
    state = request.app.state
    email = body.email.lower()
    await check_attempt(request, email)
    account = await find_login(state.db_pool, email)
    valid = await to_thread.run_sync(
        verify_password, account["password_hash"] if account else state.dummy_password_hash,
        body.password.get_secret_value(), limiter=state.auth_hash_limiter,
    )
    if not valid or account is None:
        raise unauthorized("Invalid email or password")
    token, ttl = issue_token(state.auth, account["id"])
    response.headers["Cache-Control"] = "no-store"
    return {"access_token": token, "expires_in": ttl, "account": account}
