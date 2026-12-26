from typing import Literal

from psycopg_pool import AsyncConnectionPool

from app.schemas.order_events import OrderPlacedEvent, OrderStatusChangedEvent
from app.services.delivery_assignment_jobs import enqueue_ready_order


ConsumerName = Literal["notifications", "analytics", "delivery-assignment"]


async def apply_order_event(
    pool: AsyncConnectionPool,
    consumer_name: ConsumerName,
    event: OrderPlacedEvent | OrderStatusChangedEvent,
) -> bool | None:
    if consumer_name == "delivery-assignment" and (
        not isinstance(event, OrderStatusChangedEvent) or event.payload.status != "READY"
    ):
        return None

    async with pool.connection() as connection:
        # Claim and apply atomically.
        registered = await connection.execute(
            """
            INSERT INTO processed_events (consumer_name, event_id)
            VALUES (%s, %s)
            ON CONFLICT (consumer_name, event_id) DO NOTHING
            RETURNING event_id
            """,
            (consumer_name, event.event_id),
        )
        if await registered.fetchone() is None:
            return False

        if consumer_name == "notifications":
            if isinstance(event, OrderPlacedEvent):
                message = f"Order {event.order_id} was placed."
            else:
                message = (
                    f"Order {event.order_id} changed from "
                    f"{event.payload.previous_status} to {event.payload.status}."
                )
            await connection.execute(
                """
                INSERT INTO simulated_notifications (event_id, order_id, event_type, message)
                VALUES (%s, %s, %s, %s)
                """,
                (event.event_id, event.order_id, event.event_type, message),
            )
        elif consumer_name == "analytics":
            await connection.execute(
                """
                INSERT INTO order_event_counters (event_type, event_count)
                VALUES (%s, 1)
                ON CONFLICT (event_type) DO UPDATE
                SET event_count = order_event_counters.event_count + 1
                """,
                (event.event_type,),
            )
        else:
            await enqueue_ready_order(connection, event.order_id)
        return True
