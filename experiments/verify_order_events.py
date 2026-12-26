import argparse
import asyncio
from contextlib import AsyncExitStack
from uuid import uuid4

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition

from app.core.order_events import event_metadata, kafka_bootstrap_servers
from app.schemas.order_events import OrderPlacedEvent, OrderPlacedPayload


def make_consumer(topic, group):
    return AIOKafkaConsumer(
        topic, bootstrap_servers=kafka_bootstrap_servers(), group_id=group,
        auto_offset_reset="earliest", enable_auto_commit=False, request_timeout_ms=5000,
    )


async def send(producer, topic, order_id):
    event = OrderPlacedEvent(
        **event_metadata(order_id),
        payload=OrderPlacedPayload(customer_id=1, restaurant_id=1, total_price_paise=12500, source="direct"),
    )
    key = str(order_id).encode()
    body = event.model_dump_json().encode()
    record = await producer.send_and_wait(topic, key=key, value=body)
    return (record.partition, record.offset), (key, body)


async def read_and_commit(consumer, count):
    records = {}
    previous_offset = {}
    for _ in range(count):
        record = await consumer.getone()
        assert record.offset > previous_offset.get(record.partition, -1)
        previous_offset[record.partition] = record.offset
        records[record.partition, record.offset] = (record.key, record.value)
        await consumer.commit({TopicPartition(record.topic, record.partition): record.offset + 1})
    return records


async def verify(topic):
    suffix = uuid4().hex[:12]
    notifications = f"dispatch.verify.notifications.{suffix}"
    analytics = f"dispatch.verify.analytics.{suffix}"
    partitions = {TopicPartition(topic, number) for number in range(3)}

    async with asyncio.timeout(75), AIOKafkaProducer(
        bootstrap_servers=kafka_bootstrap_servers(), acks="all", request_timeout_ms=5000,
    ) as producer:
        assert await producer.partitions_for(topic) == {0, 1, 2}
        expected = {}
        for order_id in range(1, 13):
            first, first_value = await send(producer, topic, order_id)
            second, second_value = await send(producer, topic, order_id)
            assert first[0] == second[0] and second[1] == first[1] + 1
            expected.update({first: first_value, second: second_value})
        assert {partition for partition, _ in expected} == {0, 1, 2}
        print(f"12 keys kept their pairs together across all 3 partitions ({len(expected)} records).")

        async with AsyncExitStack() as clients:
            first = await clients.enter_async_context(make_consumer(topic, notifications))
            second = await clients.enter_async_context(make_consumer(topic, notifications))
            other = await clients.enter_async_context(make_consumer(topic, analytics))
            while True:
                left, right = first.assignment(), second.assignment()
                if left and right and not left & right and left | right == partitions:
                    break
                await asyncio.sleep(0.1)
            first_count = sum(TopicPartition(topic, partition) in left for partition, _ in expected)
            left_records, right_records, independent = await asyncio.gather(
                read_and_commit(first, first_count),
                read_and_commit(second, len(expected) - first_count),
                read_and_commit(other, len(expected)),
            )
            assert not left_records.keys() & right_records.keys()
            assert left_records | right_records == independent == expected
            print(f"Same group split {len(left)}+{len(right)} partitions and "
                  f"{len(left_records)}+{len(right_records)} records.")
            print(f"Independent group read all {len(independent)} records in partition order.")

        marker, marker_value = await send(producer, topic, 1)
        async with make_consumer(topic, notifications) as restarted:
            assert await read_and_commit(restarted, 1) == {marker: marker_value}
        print(f"Restarted group resumed at partition {marker[0]}, offset {marker[1]}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Verify Kafka behavior on a fresh three-partition topic")
    parser.add_argument("--topic", required=True, help="a fresh dispatch.order.verify.* topic")
    args = parser.parse_args()
    if not args.topic.startswith("dispatch.order.verify."):
        parser.error("Use a fresh dispatch.order.verify.* topic")
    asyncio.run(verify(args.topic))
