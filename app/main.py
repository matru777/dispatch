import logging
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from psycopg_pool import AsyncConnectionPool, PoolTimeout
from redis.exceptions import RedisError

from app.api import carts, orders, restaurants
from app.core.cache import (
    DEFAULT_NEGATIVE_TTL,
    DEFAULT_TTL,
    DEFAULT_TTL_JITTER,
    cache_seconds,
)
from app.core.db import connection_options
from app.core.redis_client import create_redis_client
from app.services.orders import OrderError


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(application: FastAPI):
    # Open the database pool.
    async with (
        AsyncConnectionPool(
            kwargs=connection_options(), min_size=2, max_size=10, timeout=5, open=False
        ) as pool,
        AsyncExitStack() as resources,
    ):
        await pool.wait(timeout=5)
        application.state.db_pool = pool
        application.state.cache_ttl = cache_seconds(
            "REDIS_CACHE_TTL_SECONDS", DEFAULT_TTL
        )
        application.state.cache_negative_ttl = cache_seconds(
            "REDIS_CACHE_NEGATIVE_TTL_SECONDS", DEFAULT_NEGATIVE_TTL
        )
        application.state.cache_ttl_jitter = cache_seconds(
            "REDIS_CACHE_TTL_JITTER_SECONDS", DEFAULT_TTL_JITTER, minimum=0
        )

        # Probe the optional Redis connection.
        application.state.redis_client = None
        try:
            client = create_redis_client()
            resources.push_async_callback(client.aclose)
            application.state.redis_client = client
            await client.ping()
        except (RedisError, ValueError):
            logger.warning("Redis is unavailable at startup. Continuing with PostgreSQL.")
        yield


app = FastAPI(title="Dispatch", lifespan=lifespan)


@app.exception_handler(PoolTimeout)
def handle_pool_timeout(_request: Request, _exception: PoolTimeout) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "Database connection unavailable"})


@app.exception_handler(OrderError)
def handle_order_error(_request: Request, error: OrderError) -> JSONResponse:
    status = {"missing": 404, "conflict": 409, "invalid": 422}[error.kind]
    return JSONResponse(status_code=status, content={"detail": str(error)})


@app.get("/health")
def health():
    return {"status": "ok"}


app.include_router(restaurants.router)
app.include_router(orders.router)
app.include_router(carts.router)
