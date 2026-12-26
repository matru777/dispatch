import asyncio
import logging

from aiokafka.errors import KafkaError
from psycopg_pool import AsyncConnectionPool

from app.core.db import connection_options
from app.core.observability import OUTBOX_TRANSPORT_FAILURES, configure_logging, worker_metrics
from app.core.order_events import ORDER_EVENTS_TOPIC, order_event_producer
from app.core.outbox import relay_one
from app.core.worker_runtime import stop_on_signals, wait_for_stop


logger = logging.getLogger(__name__)


async def run_relay(stop: asyncio.Event, topic: str = ORDER_EVENTS_TOPIC) -> None:
    options = {**connection_options(), "options": "-c statement_timeout=5000"}
    async with AsyncConnectionPool(kwargs=options, min_size=1, max_size=1, timeout=5, open=False) as pool:
        await pool.wait(timeout=5)
        while not stop.is_set():
            try:
                async with order_event_producer(topic) as producer:
                    logger.info("Outbox relay connected to Kafka")
                    while not stop.is_set():
                        # Bound in-flight sends outside PostgreSQL.
                        if not producer.delivery_pending() and await relay_one(pool, producer.publish):
                            continue
                        await wait_for_stop(stop, 0.25)
            except (KafkaError, OSError) as error:
                OUTBOX_TRANSPORT_FAILURES.inc()
                logger.warning("Kafka unavailable to outbox relay (%s)", type(error).__name__)
                await wait_for_stop(stop, 1)


async def main() -> None:
    with worker_metrics(), stop_on_signals() as stop:
        await run_relay(stop)


if __name__ == "__main__":
    configure_logging()
    asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
