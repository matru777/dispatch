import logging
import os
import secrets
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from anyio import CapacityLimiter
from psycopg_pool import AsyncConnectionPool, PoolTimeout
from redis.exceptions import RedisError

from app.api import authentication, carts, delivery_partners, delivery_tracking, metrics, orders, restaurants, workspaces
from app.core.auth import PASSWORD_HASHER, auth_settings
from app.core.cache import (
    DEFAULT_NEGATIVE_TTL,
    DEFAULT_TTL,
    DEFAULT_TTL_JITTER,
    cache_seconds,
)
from app.core.db import connection_options
from app.core.idempotency import IdempotencyError
from app.core.observability import HttpObservationMiddleware, configure_logging
from app.core.rate_limit import rate_limit_request, rate_limit_settings
from app.core.redis_client import create_redis_client
from app.services.orders import OrderError


logger = logging.getLogger(__name__)
DUMMY_PASSWORD_HASH = PASSWORD_HASHER.hash(secrets.token_urlsafe(32))


@asynccontextmanager
async def lifespan(application: FastAPI):
    configure_logging()
    application.state.auth = auth_settings()
    application.state.auth_hash_limiter = CapacityLimiter(4)
    application.state.dummy_password_hash = DUMMY_PASSWORD_HASH
    application.state.rate_limit = rate_limit_settings()
    application.state.delivery_location_freshness = cache_seconds("DELIVERY_LOCATION_FRESHNESS_SECONDS", 30)
    application.state.delivery_tracking_enabled = (
        os.getenv("DELIVERY_TRACKING_ENABLED", "false").strip().lower() in {"true", "1"}
    )
    if application.state.auth.production and application.state.delivery_tracking_enabled:
        raise ValueError("Delivery tracking is available only in local mode")
    application.state.delivery_tracking_refresh_seconds = cache_seconds("DELIVERY_TRACKING_REFRESH_SECONDS", 5)
    application.state.order_events_enabled = (
        os.getenv("KAFKA_ORDER_EVENTS_ENABLED", "false").strip().lower() in {"true", "1"}
    )

    # Open the database pool.
    async with (
        AsyncConnectionPool(
            kwargs=connection_options(), min_size=2, max_size=10, timeout=5, open=False
        ) as pool,
        AsyncExitStack() as resources,
    ):
        await pool.wait(timeout=5)
        async with pool.connection() as connection:
            schema = await connection.execute("SELECT to_regclass('user_accounts')")
            if (await schema.fetchone())[0] is None:
                raise RuntimeError("Missing user_accounts table. Run python -m database.setup_db.")
        application.state.db_pool = pool

        # Load cache settings.
        application.state.cache_ttl = cache_seconds(
            "REDIS_CACHE_TTL_SECONDS", DEFAULT_TTL
        )
        application.state.cache_negative_ttl = cache_seconds(
            "REDIS_CACHE_NEGATIVE_TTL_SECONDS", DEFAULT_NEGATIVE_TTL
        )
        application.state.cache_ttl_jitter = cache_seconds(
            "REDIS_CACHE_TTL_JITTER_SECONDS", DEFAULT_TTL_JITTER, minimum=0
        )

        # Probe optional Redis.
        application.state.redis_client = None
        try:
            client = create_redis_client()
            resources.push_async_callback(client.aclose)
            # Keep the client so it can reconnect after a failed ping.
            application.state.redis_client = client
            await client.ping()
        except (RedisError, ValueError):
            logger.warning("Redis is unavailable at startup. Continuing with PostgreSQL.")
        yield


app = FastAPI(title="Dispatch", lifespan=lifespan, root_path=os.getenv("DISPATCH_API_ROOT_PATH", ""))
app.middleware("http")(rate_limit_request)
app.add_middleware(HttpObservationMiddleware)


@app.exception_handler(RequestValidationError)
async def handle_request_validation(request: Request, error: RequestValidationError):
    if request.url.path.rstrip("/") in {"/auth/register", "/auth/login"}:
        # A validation error can include the raw password or request body.
        return JSONResponse(status_code=422, content={"detail": "Invalid authentication input"})
    return await request_validation_exception_handler(request, error)


@app.exception_handler(PoolTimeout)
def handle_pool_timeout(_request: Request, _exception: PoolTimeout) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "Database connection unavailable"})


@app.exception_handler(OrderError)
def handle_order_error(_request: Request, error: OrderError) -> JSONResponse:
    status = {"missing": 404, "conflict": 409, "invalid": 422}[error.kind]
    return JSONResponse(status_code=status, content={"detail": str(error)})


@app.exception_handler(IdempotencyError)
def handle_idempotency_error(_request: Request, error: IdempotencyError) -> JSONResponse:
    return JSONResponse(status_code=error.status, content={"detail": str(error)})


@app.get("/health")
def health():
    return {"status": "ok"}


app.include_router(restaurants.router)
app.include_router(orders.router)
app.include_router(carts.router)
app.include_router(delivery_partners.router)
app.include_router(delivery_tracking.router)
app.include_router(authentication.router)
app.include_router(metrics.router)
app.include_router(workspaces.router)
