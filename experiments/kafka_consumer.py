import argparse
import asyncio
import json
import os

from aiokafka import AIOKafkaConsumer, TopicPartition
from aiokafka.errors import KafkaError


TOPIC = "dispatch.demo.events"


async def consume_events(offset: int, count: int) -> None:
    consumer = AIOKafkaConsumer(
        bootstrap_servers=os.getenv("KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:59092"),
        enable_auto_commit=False,
        request_timeout_ms=5000,
        auto_offset_reset="none",
        value_deserializer=json.loads,
    )
    try:
        async with asyncio.timeout(15):
            await consumer.start()
            # Replay one explicit partition.
            partition = TopicPartition(TOPIC, 0)
            consumer.assign([partition])
            consumer.seek(partition, offset)

            for _ in range(count):
                record = await consumer.getone()
                key = record.key.decode("utf-8") if record.key is not None else None
                print(json.dumps({
                    "topic": record.topic,
                    "partition": record.partition,
                    "offset": record.offset,
                    "key": key,
                    "event": record.value,
                }))
    finally:
        async with asyncio.timeout(5):
            await consumer.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Read a finite batch of Dispatch demo events")
    parser.add_argument("--offset", type=int, default=0, help="first offset to read")
    parser.add_argument("--count", type=int, default=3, help="number of records to read")
    args = parser.parse_args()
    if args.offset < 0 or args.count < 1:
        parser.error("--offset must be nonnegative and --count must be positive")

    try:
        asyncio.run(consume_events(args.offset, args.count))
    except TimeoutError:
        raise SystemExit("Kafka consumer timed out waiting for the requested batch.") from None
    except KafkaError as error:
        raise SystemExit(f"Kafka consumer failed: {error}") from None


if __name__ == "__main__":
    main()
