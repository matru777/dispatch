import asyncio
import logging

from psycopg import InterfaceError, OperationalError
from psycopg.errors import QueryCanceled, TransactionRollback
from psycopg_pool import AsyncConnectionPool, PoolTimeout
from redis.asyncio import Redis

from app.core.cache import cache_seconds
from app.core.db import connection_options
from app.core.observability import ASSIGNMENT_RESULTS, configure_logging, worker_metrics
from app.core.redis_client import create_redis_client
from app.core.worker_runtime import stop_on_signals, wait_for_stop
from app.services.delivery_assignment_jobs import claim_job, settle_unsuccessful_job
from app.services.delivery_assignments import (
    AssignmentClaimLost, AssignmentError, AssignmentUnavailable, assign_order,
)


logger = logging.getLogger(__name__)
RETRYABLE_DATABASE_ERRORS = (OperationalError, InterfaceError, PoolTimeout, QueryCanceled, TransactionRollback)


async def process_one(
    pool: AsyncConnectionPool, redis: Redis, freshness_seconds: int, retry_base: int, retry_cap: int,
) -> bool:
    job = await claim_job(pool)
    if job is None:
        return False

    try:
        await assign_order(pool, redis, job["order_id"], freshness_seconds, claim_token=job["claim_token"])
    except AssignmentClaimLost:
        logger.debug("assignment_claim_lost", extra={"order_id": job["order_id"]})
    except AssignmentUnavailable as error:
        exponent = min(job["attempts"] - 1, retry_cap.bit_length())
        delay = min(retry_cap, retry_base * 2**exponent)
        if await settle_unsuccessful_job(pool, job, str(error), delay):
            ASSIGNMENT_RESULTS.labels("automatic", "retry").inc()
            logger.info("Assignment retry scheduled in %ss", delay, extra={"order_id": job["order_id"]})
    except AssignmentError as error:
        if await settle_unsuccessful_job(pool, job, str(error), None):
            ASSIGNMENT_RESULTS.labels("automatic", "skipped").inc()
            logger.info("assignment_skipped", extra={"order_id": job["order_id"]})
    else:
        logger.info("assignment_completed", extra={"order_id": job["order_id"]})
    return True


async def run_assignment_worker(stop: asyncio.Event) -> None:
    options = {**connection_options(), "options": "-c statement_timeout=5000"}
    freshness = cache_seconds("DELIVERY_LOCATION_FRESHNESS_SECONDS", 30)
    retry_base = cache_seconds("DELIVERY_ASSIGNMENT_RETRY_BASE_SECONDS", 2)
    retry_cap = cache_seconds("DELIVERY_ASSIGNMENT_RETRY_CAP_SECONDS", 60)
    async with (
        AsyncConnectionPool(kwargs=options, min_size=1, max_size=1, timeout=2, open=False) as pool,
        create_redis_client() as redis,
    ):
        while not stop.is_set():
            try:
                if await process_one(pool, redis, freshness, retry_base, retry_cap):
                    continue
            except RETRYABLE_DATABASE_ERRORS as error:
                ASSIGNMENT_RESULTS.labels("automatic", "database_error").inc()
                # Unfinished claims become due when the lease expires.
                logger.warning("Assignment worker database operation failed (%s)", type(error).__name__)
                await wait_for_stop(stop, 1)
                continue
            await wait_for_stop(stop, 0.25)


async def main() -> None:
    with worker_metrics(), stop_on_signals() as stop:
        await run_assignment_worker(stop)


if __name__ == "__main__":
    configure_logging()
    asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
