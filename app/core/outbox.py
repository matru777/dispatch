import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping

from psycopg import AsyncCursor
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.core.order_events import event_metadata
from app.core.observability import OUTBOX_LATENCY, OUTBOX_RESULTS
from app.schemas.order_events import (
    OrderPlacedEvent,
    OrderPlacedPayload,
    OrderSource,
    OrderStatusChangedEvent,
    OrderStatusChangedPayload,
)
from app.schemas.orders import OrderStatus


logger = logging.getLogger(__name__)


async def enqueue_order_placed(cursor: AsyncCursor[DictRow], order: Mapping, source: OrderSource) -> None:
    await enqueue_event(cursor, OrderPlacedEvent(
        **event_metadata(order["id"]),
        payload=OrderPlacedPayload(
            customer_id=order["customer_id"],
            restaurant_id=order["restaurant_id"],
            total_price_paise=order["total_price_paise"],
            source=source,
        ),
    ))


async def enqueue_status_changed(
    cursor: AsyncCursor[DictRow], order: Mapping, previous_status: OrderStatus
) -> None:
    await enqueue_event(cursor, OrderStatusChangedEvent(
        **event_metadata(order["id"]),
        payload=OrderStatusChangedPayload(previous_status=previous_status, status=order["status"]),
    ))


async def enqueue_event(
    cursor: AsyncCursor[DictRow], event: OrderPlacedEvent | OrderStatusChangedEvent
) -> None:
    # Use the business transaction.
    await cursor.execute(
        """
        INSERT INTO outbox_events (event_id, order_id, event_type, payload)
        VALUES (%s, %s, %s, %s)
        """,
        (event.event_id, event.order_id, event.event_type, Jsonb(event.model_dump(mode="json"))),
    )


async def relay_one(
    pool: AsyncConnectionPool, publish: Callable[[int, dict], Awaitable[None]]
) -> bool:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        # An earlier pending event blocks this order even during backoff.
        await cursor.execute(
            """
            SELECT pending.id, pending.event_id, pending.order_id, pending.payload, pending.attempt_count
            FROM outbox_events AS pending
            WHERE pending.published_at IS NULL
              AND pending.next_retry_at <= statement_timestamp()
              AND NOT EXISTS (
                  SELECT 1
                  FROM outbox_events AS earlier
                  WHERE earlier.order_id = pending.order_id
                    AND earlier.id < pending.id
                    AND earlier.published_at IS NULL
              )
            ORDER BY pending.next_retry_at, pending.id
            LIMIT 1
            FOR UPDATE OF pending SKIP LOCKED
            """
        )
        event = await cursor.fetchone()
        if event is None:
            return False

        try:
            async with asyncio.timeout(2):
                await publish(event["order_id"], event["payload"])
        except OSError as error:
            delay = min(60, 2 ** min(event["attempt_count"], 6))
            detail = str(error) or type(error).__name__
            await cursor.execute(
                """
                UPDATE outbox_events
                SET attempt_count = attempt_count + 1,
                    next_retry_at = clock_timestamp() + %s * INTERVAL '1 second',
                    last_error = %s
                WHERE id = %s
                """,
                (delay, detail[:1000], event["id"]),
            )
            succeeded = False
            error_type = type(error).__name__
        else:
            # Record acknowledgment before releasing the claim.
            await cursor.execute(
                """
                UPDATE outbox_events
                SET published_at = clock_timestamp(), attempt_count = attempt_count + 1, last_error = NULL
                WHERE id = %s
                RETURNING EXTRACT(epoch FROM published_at - created_at) AS delay
                """,
                (event["id"],),
            )
            latency = (await cursor.fetchone())["delay"]
            succeeded = True
    metadata = {"order_id": event["order_id"], "event_id": str(event["event_id"])}
    if succeeded:
        OUTBOX_RESULTS.labels("published").inc()
        OUTBOX_LATENCY.observe(max(0, float(latency)))
        logger.debug("outbox_published", extra=metadata)
    else:
        OUTBOX_RESULTS.labels("retry").inc()
        logger.warning("Outbox event %s retry in %ss (%s)", event["event_id"], delay, error_type, extra=metadata)
    return True
