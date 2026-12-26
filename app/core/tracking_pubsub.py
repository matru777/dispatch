import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager

from redis.asyncio import Redis
from redis.exceptions import RedisError
from app.core.observability import TRACKING_FAILURES


logger = logging.getLogger(__name__)


def tracking_channel(order_id: int) -> str:
    return f"dispatch:tracking:order:{order_id}"


async def publish_tracking_change(redis: Redis | None, order_id: int | None) -> None:
    if redis is None or order_id is None:
        return
    try:
        async with asyncio.timeout(1):
            # Subscribers fetch coordinates from PostgreSQL.
            await redis.publish(tracking_channel(order_id), "changed")
    except (RedisError, TimeoutError) as error:
        TRACKING_FAILURES.labels("publish").inc()
        logger.warning("Tracking notification failed for order %s (%s)", order_id, type(error).__name__)


@asynccontextmanager
async def subscribe_to_tracking(redis: Redis | None, order_id: int):
    async with AsyncExitStack() as resources:
        subscription = None
        if redis is not None:
            try:
                async with asyncio.timeout(1):
                    subscription = await resources.enter_async_context(redis.pubsub())
                    await subscription.subscribe(tracking_channel(order_id))
                    # Consume the subscription acknowledgment before reading PostgreSQL.
                    while True:
                        message = await subscription.get_message(timeout=1)
                        if message is not None and message["type"] == "subscribe":
                            break
            except (RedisError, TimeoutError) as error:
                TRACKING_FAILURES.labels("subscribe").inc()
                logger.warning("Tracking subscription failed for order %s (%s)", order_id, type(error).__name__)
                await resources.aclose()
                subscription = None
        yield subscription
