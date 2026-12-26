import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from math import ceil, isfinite

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from redis.exceptions import RedisError
from app.core.observability import RATE_LIMIT


logger = logging.getLogger("uvicorn.error.dispatch.rate_limit")
EXEMPT_PATHS = {"/health", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json", "/metrics"}
MAX_LUA_INTEGER = 2**53 - 1

TOKEN_BUCKET_SCRIPT = """
local capacity = tonumber(ARGV[1])
local refill_rate = tonumber(ARGV[2])
local bucket = redis.call("HMGET", KEYS[1], "tokens", "updated_at_us")
local server_time = redis.call("TIME")
local now_us = tonumber(server_time[1]) * 1000000 + tonumber(server_time[2])

-- Refill from Redis time.
local previous_us = tonumber(bucket[2]) or now_us
local updated_at_us = math.max(now_us, previous_us)
local elapsed_seconds = (updated_at_us - previous_us) / 1000000
local tokens = tonumber(bucket[1]) or capacity
tokens = math.min(capacity, tokens + elapsed_seconds * refill_rate)

-- Admit or compute retry delay.
local allowed = 0
local retry_ms = 0
if tokens >= 1 then
    allowed = 1
    tokens = tokens - 1
else
    retry_ms = math.ceil((1 - tokens) / refill_rate * 1000)
end

-- Preserve fractions and timestamp precision.
redis.call("HSET", KEYS[1], "tokens", string.format("%.17g", tokens),
    "updated_at_us", string.format("%.0f", updated_at_us))
redis.call("PEXPIRE", KEYS[1], ARGV[3])
return {allowed, retry_ms}
"""


@dataclass(frozen=True)
class RateLimitSettings:
    capacity: int
    refill_rate: float
    expiry_ms: int


def rate_limit_settings() -> RateLimitSettings | None:
    enabled = os.getenv("REDIS_RATE_LIMIT_ENABLED", "false").strip().lower()
    if enabled in {"false", "0"}:
        return None
    if enabled not in {"true", "1"}:
        raise ValueError("REDIS_RATE_LIMIT_ENABLED must be true or false")

    capacity = int(os.getenv("REDIS_RATE_LIMIT_CAPACITY", "60"))
    refill_rate = float(os.getenv("REDIS_RATE_LIMIT_REFILL_PER_SECOND", "10"))
    if not 1 <= capacity <= MAX_LUA_INTEGER:
        raise ValueError("REDIS_RATE_LIMIT_CAPACITY must be a positive integer within Lua's exact range")
    if not isfinite(refill_rate) or refill_rate <= 0:
        raise ValueError("REDIS_RATE_LIMIT_REFILL_PER_SECOND must be a positive finite number")

    # Expire once inactivity would refill an empty bucket.
    full_refill_ms = capacity / refill_rate * 1000
    if not isfinite(full_refill_ms) or full_refill_ms > MAX_LUA_INTEGER:
        raise ValueError("Rate limit bucket refill time is too large")
    return RateLimitSettings(capacity, refill_rate, max(1, ceil(full_refill_ms)))


def bucket_key(client_ip: str) -> str:
    return f"dispatch:rate-limit:ip:{client_ip}"


async def consume_token(
    redis: Redis, client_ip: str, settings: RateLimitSettings, *, namespace: str | None = None,
) -> tuple[bool, int]:
    allowed, retry_ms = await redis.eval(
        TOKEN_BUCKET_SCRIPT,
        1,
        bucket_key(client_ip) if namespace is None else f"dispatch:rate-limit:{namespace}:{client_ip}",
        settings.capacity,
        settings.refill_rate,
        settings.expiry_ms,
    )
    return bool(allowed), retry_ms


async def rate_limit_request(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    state = request.app.state
    settings = state.rate_limit
    client = request.client
    if settings is None or client is None or request.url.path.rstrip("/") in EXEMPT_PATHS:
        return await call_next(request)

    redis = state.redis_client
    if redis is None:
        RATE_LIMIT.labels("general", "unavailable").inc()
        return await call_next(request)

    try:
        allowed, retry_ms = await consume_token(redis, client.host, settings)
    except RedisError as error:
        RATE_LIMIT.labels("general", "unavailable").inc()
        logger.warning("Rate limit unavailable. Admitting request (%s).", type(error).__name__)
        return await call_next(request)

    if allowed:
        RATE_LIMIT.labels("general", "admitted").inc()
        return await call_next(request)

    RATE_LIMIT.labels("general", "rejected").inc()
    retry_seconds = max(1, (retry_ms + 999) // 1000)
    return JSONResponse(
        status_code=429,
        content={"detail": "Too many requests"},
        headers={"Retry-After": str(retry_seconds)},
    )
