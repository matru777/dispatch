import argparse
import asyncio
import base64
import logging
import os
from functools import partial
from time import perf_counter

from aiokafka import AIOKafkaConsumer, ConsumerRebalanceListener
from aiokafka.errors import CommitFailedError, KafkaError
from psycopg import Error, InterfaceError, OperationalError
from psycopg.errors import QueryCanceled, TransactionRollback
from psycopg_pool import AsyncConnectionPool, PoolTimeout
from pydantic import ValidationError

from app.core.db import connection_options
from app.core.observability import KAFKA_DURATION, KAFKA_LAG, KAFKA_RESULTS, KAFKA_RETRIES, configure_logging, worker_metrics
from app.core.order_events import ORDER_EVENTS_TOPIC, kafka_bootstrap_servers, order_event_producer
from app.core.worker_runtime import stop_on_signals, wait_for_stop
from app.schemas.order_events import ORDER_EVENT_ADAPTER
from app.services.order_event_consumers import apply_order_event


logger = logging.getLogger(__name__)
DEAD_LETTER_TOPIC = "dispatch.order.events.dlq"
WORKER_ACTIONS = {
    "notifications": "notification_persisted",
    "analytics": "analytics_counted",
    "delivery-assignment": "ready_event_processed",
}
RETRYABLE_ERRORS = (OperationalError, InterfaceError, PoolTimeout, QueryCanceled, TransactionRollback, OSError)


class AssignmentEpoch(ConsumerRebalanceListener):
    def __init__(self):
        self.value = 0

    async def on_partitions_revoked(self, revoked):
        self.value += 1

    async def on_partitions_assigned(self, assigned):
        pass


def encode_bytes(value: bytes | None) -> str | None:
    return base64.b64encode(value).decode("ascii") if value is not None else None


def dead_letter_payload(worker, record, error: ValidationError) -> dict:
    return {
        "consumer_name": worker,
        "source": {
            "topic": record.topic,
            "partition": record.partition,
            "offset": record.offset,
            "timestamp_ms": record.timestamp,
        },
        "key_base64": encode_bytes(record.key),
        "value_base64": encode_bytes(record.value),
        "headers": [
            {"name": name, "value_base64": encode_bytes(value)} for name, value in record.headers
        ],
        "failure": {
            "type": type(error).__name__,
            "errors": error.errors(include_input=False, include_context=False, include_url=False),
        },
    }


async def process_record(worker, pool, dead_letter_producer, record) -> str:
    try:
        event = ORDER_EVENT_ADAPTER.validate_json(record.value)
    except ValidationError as error:
        key = f"{record.topic}:{record.partition}:{record.offset}".encode()
        async with asyncio.timeout(5):
            while dead_letter_producer.delivery_pending():
                await asyncio.sleep(0.1)
            await dead_letter_producer.publish_key(key, dead_letter_payload(worker, record, error))
        return "dead_lettered"

    applied = await apply_order_event(pool, worker, event)
    if applied is None:
        return "event_ignored"
    logger.debug("order_event_applied", extra={
        "worker": worker, "order_id": event.order_id, "event_id": str(event.event_id),
        "outcome": "applied" if applied else "duplicate",
    })
    return WORKER_ACTIONS[worker] if applied else "duplicate_skipped"


async def handle_record(consumer, partition, record, process, stop, assignment, epoch, *, worker="unknown") -> None:
    delay = 1
    started = perf_counter()
    while not stop.is_set():
        if epoch != assignment.value or partition not in consumer.assignment():
            raise CommitFailedError("Partition reassigned while processing; resume from the committed offset")
        try:
            action = await process(record)
        except RETRYABLE_ERRORS as error:
            KAFKA_RETRIES.labels(worker).inc()
            logger.warning(
                "Retrying %s:%s:%s in %ss (%s)",
                record.topic, record.partition, record.offset, delay, type(error).__name__,
            )
            await wait_for_stop(stop, delay)
            delay = min(60, delay * 2)
            continue

        # On uncertain commits, restart from Kafka's stored position.
        if epoch != assignment.value or partition not in consumer.assignment():
            raise CommitFailedError("Partition reassigned before offset commit")
        async with asyncio.timeout(5):
            await consumer.commit({partition: record.offset + 1})
        KAFKA_RESULTS.labels(worker, action).inc()
        KAFKA_DURATION.labels(worker).observe(perf_counter() - started)
        log = logger.warning if action == "dead_lettered" else logger.debug
        log("kafka_offset_committed", extra={
            "worker": worker, "outcome": action, "partition": record.partition, "offset": record.offset,
        })
        return


async def sample_lag(consumer, worker, stop, assignment):
    previous = set()
    try:
        while not stop.is_set():
            epoch = assignment.value
            lag = {}
            try:
                async with asyncio.timeout(2):
                    partitions = consumer.assignment()
                    if partitions:
                        end_offsets = await consumer.end_offsets(partitions)
                        for partition, end in end_offsets.items():
                            committed = await consumer.committed(partition)
                            if committed is None:
                                committed = (await consumer.beginning_offsets([partition]))[partition]
                            lag[partition.partition] = max(0, end - committed)
                if epoch != assignment.value:
                    lag.clear()
            except (KafkaError, TimeoutError, OSError):
                lag.clear()
            for index in previous - lag.keys():
                KAFKA_LAG.remove(worker, index)
            for index, count in lag.items():
                KAFKA_LAG.labels(worker, index).set(count)
            previous = set(lag)
            await wait_for_stop(stop, 5)
    finally:
        for index in previous:
            KAFKA_LAG.remove(worker, index)


async def run_worker(worker: str, topic: str, group_id: str, dlq_topic: str, stop: asyncio.Event) -> None:
    assignment = AssignmentEpoch()
    consumer = AIOKafkaConsumer(
        bootstrap_servers=kafka_bootstrap_servers(),
        group_id=group_id,
        auto_offset_reset="earliest",
        enable_auto_commit=False,
        request_timeout_ms=5000,
    )
    consumer.subscribe([topic], listener=assignment)
    options = {**connection_options(), "options": "-c statement_timeout=5000"}
    lag_task = None
    try:
        async with (
            AsyncConnectionPool(kwargs=options, min_size=1, max_size=1, timeout=2, open=False) as pool,
            order_event_producer(dlq_topic) as dead_letter_producer,
        ):
            async with asyncio.timeout(15):
                await consumer.start()
            process = partial(process_record, worker, pool, dead_letter_producer)
            if os.getenv("DISPATCH_WORKER_METRICS_PORT"):
                lag_task = asyncio.create_task(sample_lag(consumer, worker, stop, assignment))
            logger.info("Started worker=%s topic=%s group=%s", worker, topic, group_id)
            while not stop.is_set():
                epoch = assignment.value
                batches = await consumer.getmany(timeout_ms=500, max_records=1)
                for partition, records in batches.items():
                    for record in records:
                        await handle_record(consumer, partition, record, process, stop, assignment, epoch, worker=worker)
    finally:
        if lag_task is not None:
            lag_task.cancel()
            await asyncio.gather(lag_task, return_exceptions=True)
        async with asyncio.timeout(5):
            await consumer.stop()


async def run_until_signal(worker: str, topic: str, group_id: str, dlq_topic: str) -> None:
    with worker_metrics(), stop_on_signals() as stop:
        await run_worker(worker, topic, group_id, dlq_topic, stop)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a standalone Dispatch order-event worker")
    parser.add_argument("worker", choices=WORKER_ACTIONS)
    parser.add_argument("--topic", default=ORDER_EVENTS_TOPIC)
    parser.add_argument("--group-id", help="override the worker's default group")
    parser.add_argument("--dead-letter-topic", default=os.getenv("KAFKA_ORDER_EVENTS_DLQ_TOPIC", DEAD_LETTER_TOPIC))
    args = parser.parse_args()
    if args.topic == args.dead_letter_topic:
        parser.error("The source and dead-letter topics must differ")
    group_id = args.group_id or f"dispatch.order.{args.worker}"
    configure_logging()
    try:
        asyncio.run(
            run_until_signal(args.worker, args.topic, group_id, args.dead_letter_topic),
            loop_factory=asyncio.SelectorEventLoop,
        )
    except (KafkaError, Error, OSError) as error:
        raise SystemExit(f"{args.worker} worker stopped: {error or type(error).__name__}") from None


if __name__ == "__main__":
    main()
