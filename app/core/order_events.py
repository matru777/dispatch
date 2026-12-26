from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4


if TYPE_CHECKING:
    from aiokafka import AIOKafkaProducer


logger = logging.getLogger(__name__)
ORDER_EVENTS_TOPIC = "dispatch.order.events"


def kafka_bootstrap_servers() -> str:
    return os.getenv("KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:59092")


def event_metadata(order_id: int) -> dict:
    return {
        "event_id": uuid4(),
        "order_id": order_id,
        "occurred_at": datetime.now(UTC),
        "schema_version": 1,
    }


class OrderEventProducer:
    def __init__(self, producer: AIOKafkaProducer, topic: str):
        self.producer = producer
        self.topic = topic
        self.delivery = None

    def delivery_pending(self) -> bool:
        if self.delivery is None:
            return False
        if not self.delivery.done():
            return True
        if not self.delivery.cancelled():
            self.delivery.exception()
        self.delivery = None
        return False

    async def publish(self, order_id: int, payload: dict) -> None:
        await self.publish_key(str(order_id).encode(), payload)

    async def publish_key(self, key: bytes, payload: dict) -> None:
        from aiokafka.errors import KafkaError

        try:
            self.delivery = await self.producer.send(
                self.topic, key=key, value=json.dumps(payload).encode()
            )
            # A timed-out wait can leave the send active.
            await asyncio.shield(self.delivery)
        except KafkaError as error:
            raise OSError(type(error).__name__) from error


@asynccontextmanager
async def order_event_producer(topic: str = ORDER_EVENTS_TOPIC):
    from aiokafka import AIOKafkaProducer
    from aiokafka.errors import KafkaError

    producer = AIOKafkaProducer(
        bootstrap_servers=kafka_bootstrap_servers(),
        acks="all",
        enable_idempotence=True,
        request_timeout_ms=3000,
    )
    try:
        async with asyncio.timeout(3):
            await producer.start()
        yield OrderEventProducer(producer, topic)
    finally:
        try:
            async with asyncio.timeout(3):
                await producer.stop()
        except (KafkaError, OSError) as error:
            logger.warning("Kafka producer shutdown failed (%s)", type(error).__name__)
