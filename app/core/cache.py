import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from random import randint
from secrets import token_hex

from pydantic import TypeAdapter, ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from app.core.observability import CACHE_FAILURES, CACHE_REQUESTS


logger = logging.getLogger("uvicorn.error.dispatch.cache")
DEFAULT_TTL = 60
DEFAULT_NEGATIVE_TTL = 10
DEFAULT_TTL_JITTER = 10
NEGATIVE_CACHE_MARKER = "dispatch:not-found"
CACHE_MISS = object()
LOCK_TTL_MS = 5_000
LOCK_WAIT_SECONDS = 2
POLL_INTERVAL_SECONDS = 0.05


def menu_cache_key(restaurant_id: int) -> str:
    return f"dispatch:restaurants:{restaurant_id}:menu"


def cache_seconds(setting: str, default: int, *, minimum: int = 1) -> int:
    try:
        seconds = int(os.environ.get(setting, default))
        if seconds >= minimum:
            return seconds
    except ValueError:
        pass
    logger.warning("Invalid %s. Using %d seconds.", setting, default)
    return default


async def read_cached(client: Redis, key: str, adapter: TypeAdapter, *, allow_negative: bool):
    cached = await client.get(key)
    if cached is None:
        return CACHE_MISS
    if allow_negative and cached == NEGATIVE_CACHE_MARKER:
        logger.info("Negative cache hit for %s", key)
        return None
    try:
        result = adapter.validate_json(cached)
    except ValidationError:
        CACHE_FAILURES.labels("decode").inc()
        logger.warning("Invalid cached response for %s", key)
        return CACHE_MISS
    logger.info("Cache hit for %s", key)
    return result


async def release_lock(client: Redis, lock_key: str, token: str) -> None:
    try:
        # Keep expired owners from releasing newer locks.
        await client.execute_command("DELEX", lock_key, "IFEQ", token)
    except RedisError as error:
        CACHE_FAILURES.labels("release").inc()
        logger.warning("Cache lock release failed for %s (%s)", lock_key, type(error).__name__)


# Serve cached or fresh data.
async def get_or_load(
    client: Redis | None,
    key: str,
    adapter: TypeAdapter,
    load: Callable[[], Awaitable[object]],
    *,
    ttl: int,
    negative_ttl: int | None = None,
    jitter: int = 0,
):
    if client is None:
        CACHE_REQUESTS.labels("bypass").inc()
        return await load()

    # Check the cache.
    allow_negative = negative_ttl is not None
    try:
        cached = await read_cached(client, key, adapter, allow_negative=allow_negative)
    except RedisError as error:
        CACHE_REQUESTS.labels("bypass").inc()
        CACHE_FAILURES.labels("read").inc()
        logger.warning("Cache read failed for %s (%s)", key, type(error).__name__)
        return await load()
    if cached is not CACHE_MISS:
        CACHE_REQUESTS.labels("negative_hit" if cached is None else "hit").inc()
        return cached
    CACHE_REQUESTS.labels("miss").inc()
    logger.info("Cache miss for %s", key)

    lock_key = f"{key}:lock"
    lease_token = token_hex(20)
    try:
        async with asyncio.timeout(LOCK_WAIT_SECONDS):
            # Acquire the lease.
            while True:
                acquired = await client.set(lock_key, lease_token, nx=True, px=LOCK_TTL_MS)
                if acquired:
                    break

                # Wait for another owner.
                await asyncio.sleep(POLL_INTERVAL_SECONDS)
                cached = await read_cached(client, key, adapter, allow_negative=allow_negative)
                if cached is not CACHE_MISS:
                    return cached
    except RedisError as error:
        CACHE_FAILURES.labels("coordination").inc()
        logger.warning("Cache lock coordination failed for %s (%s)", key, type(error).__name__)
        return await load()
    except TimeoutError:
        CACHE_FAILURES.labels("timeout").inc()
        logger.warning("Cache lock wait expired for %s", key)
        return await load()

    try:
        # Recheck after acquiring the lease.
        try:
            cached = await read_cached(client, key, adapter, allow_negative=allow_negative)
        except RedisError as error:
            CACHE_FAILURES.labels("read").inc()
            logger.warning("Cache read failed for %s (%s)", key, type(error).__name__)
            return await load()
        if cached is not CACHE_MISS:
            return cached

        # Fetch from PostgreSQL.
        result = await load()
        if result is not None:
            result = adapter.validate_python(result)
            payload = adapter.dump_json(result)
            expiration = ttl
            if jitter:
                expiration = max(1, expiration + randint(-jitter, jitter))
        elif negative_ttl is not None:
            payload = NEGATIVE_CACHE_MARKER
            expiration = negative_ttl
        else:
            return None

        # Populate with atomic expiry.
        try:
            await client.set(key, payload, ex=expiration)
        except RedisError as error:
            CACHE_FAILURES.labels("write").inc()
            logger.warning("Cache write failed for %s (%s)", key, type(error).__name__)
        return result
    finally:
        await release_lock(client, lock_key, lease_token)


async def invalidate_menu(client: Redis | None, restaurant_id: int) -> None:
    if client is None:
        return
    key = menu_cache_key(restaurant_id)
    try:
        await client.delete(key)
    except RedisError as error:
        CACHE_FAILURES.labels("invalidate").inc()
        logger.warning("Cache invalidation failed for %s (%s)", key, type(error).__name__)
