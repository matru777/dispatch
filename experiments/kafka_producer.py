import asyncio
import json
import os

from aiokafka import AIOKafkaProducer
from aiokafka.errors import KafkaError


TOPIC = "dispatch.demo.events"
EVENTS = (
    {"event_type": "order.placed", "order_id": "demo-1001"},
    {"event_type": "order.placed", "order_id": "demo-1002"},
    {"event_type": "order.accepted", "order_id": "demo-1001"},
)


async def publish_events() -> None:
    producer = AIOKafkaProducer(
        bootstrap_servers=os.getenv("KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:59092"),
        acks="all",
        request_timeout_ms=5000,
    )
    try:
        async with asyncio.timeout(15):
            await producer.start()
            for event in EVENTS:
                key = event["order_id"]
                # Wait for Kafka to acknowledge.
                record = await producer.send_and_wait(
                    TOPIC, key=key.encode("utf-8"), value=json.dumps(event).encode("utf-8")
                )
                print(json.dumps({
                    "topic": record.topic,
                    "partition": record.partition,
                    "offset": record.offset,
                    "key": key,
                    "event": event,
                }))
    finally:
        async with asyncio.timeout(5):
            await producer.stop()


if __name__ == "__main__":
    try:
        asyncio.run(publish_events())
    except TimeoutError:
        raise SystemExit("Kafka producer timed out.") from None
    except KafkaError as error:
        raise SystemExit(f"Kafka producer failed: {error}") from None
