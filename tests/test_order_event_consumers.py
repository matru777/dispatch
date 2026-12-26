import asyncio
import base64
import unittest
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from psycopg import OperationalError, sql
from psycopg.errors import ForeignKeyViolation
from psycopg_pool import AsyncConnectionPool

from app.core.db import connect, connection_options
from app.core.order_events import event_metadata
from app.schemas.order_events import OrderPlacedEvent, OrderPlacedPayload
from app.services.order_event_consumers import apply_order_event


MIGRATION = Path(__file__).resolve().parents[1] / "database" / "0044_consumer_processing.sql"


def placed_event():
    return OrderPlacedEvent(
        **event_metadata(11),
        payload=OrderPlacedPayload(customer_id=1, restaurant_id=1, total_price_paise=500, source="direct"),
    )


class ConsumerDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.schema = f"consumer_test_{uuid4().hex}"
        with connect() as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self.drop_schema)
        with connect() as connection:
            connection.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(self.schema)))
            connection.execute(MIGRATION.read_text(encoding="utf-8"))

    def drop_schema(self):
        with connect() as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))

    def run_with_pool(self, scenario):
        async def run():
            options = {**connection_options(), "options": f"-c search_path={self.schema}"}
            async with AsyncConnectionPool(kwargs=options, min_size=2, max_size=4, open=False) as pool:
                await scenario(pool)
        asyncio.run(run(), loop_factory=asyncio.SelectorEventLoop)

    def test_same_event_has_one_effect_per_consumer(self):
        async def scenario(pool):
            event = placed_event()
            for consumer in ("notifications", "analytics"):
                self.assertTrue(await apply_order_event(pool, consumer, event))
                self.assertFalse(await apply_order_event(pool, consumer, event))
            async with pool.connection() as connection:
                cursor = await connection.execute("SELECT COUNT(*) FROM processed_events")
                self.assertEqual(await cursor.fetchone(), (2,))
                cursor = await connection.execute("SELECT order_id, message FROM simulated_notifications")
                self.assertEqual(await cursor.fetchall(), [(11, "Order 11 was placed.")])
                cursor = await connection.execute("SELECT event_type, event_count FROM order_event_counters")
                self.assertEqual(await cursor.fetchall(), [("ORDER_PLACED", 1)])
        self.run_with_pool(scenario)

    def test_concurrent_duplicates_have_one_effect(self):
        async def scenario(pool):
            event = placed_event()
            results = await asyncio.gather(*(apply_order_event(pool, "analytics", event) for _ in range(8)))
            self.assertCountEqual(results, [True] + [False] * 7)
            async with pool.connection() as connection:
                cursor = await connection.execute("SELECT event_count FROM order_event_counters")
                self.assertEqual(await cursor.fetchall(), [(1,)])
        self.run_with_pool(scenario)

    def test_commit_failure_rolls_back_registration_and_notification(self):
        async def scenario(pool):
            event = placed_event()
            async with pool.connection() as connection:
                await connection.execute("CREATE TABLE allowed_notifications (event_id UUID PRIMARY KEY)")
                await connection.execute(
                    """
                    ALTER TABLE simulated_notifications
                    ADD CONSTRAINT allowed_event
                    FOREIGN KEY (event_id) REFERENCES allowed_notifications(event_id)
                    DEFERRABLE INITIALLY DEFERRED
                    """
                )
            with self.assertRaises(ForeignKeyViolation):
                await apply_order_event(pool, "notifications", event)
            async with pool.connection() as connection:
                cursor = await connection.execute(
                    """
                    SELECT (SELECT COUNT(*) FROM processed_events),
                           (SELECT COUNT(*) FROM simulated_notifications)
                    """
                )
                self.assertEqual(await cursor.fetchone(), (0, 0))
                await connection.execute("INSERT INTO allowed_notifications VALUES (%s)", (event.event_id,))
            self.assertTrue(await apply_order_event(pool, "notifications", event))
        self.run_with_pool(scenario)


@unittest.skipUnless(find_spec("aiokafka"), "optional Kafka client is not installed")
class ConsumerOffsetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from aiokafka import TopicPartition
        from app.workers import order_event_worker

        self.worker = order_event_worker
        self.partition = TopicPartition("source", 1)
        self.record = SimpleNamespace(
            topic="source", partition=1, offset=7, timestamp=123,
            value=b"\xffbad", key=b"k\x00", headers=[("header", b"\xff"), ("null", None)],
        )
        self.consumer = SimpleNamespace(assignment=lambda: {self.partition}, commit=AsyncMock())
        self.stop = asyncio.Event()
        self.assignment = self.worker.AssignmentEpoch()

    async def handle(self, process):
        await self.worker.handle_record(
            self.consumer, self.partition, self.record, process, self.stop, self.assignment, self.assignment.value
        )

    async def test_transient_database_failure_delays_offset_until_success(self):
        async def first(_record):
            self.consumer.commit.assert_not_awaited()
            if operation.await_count == 1:
                raise OperationalError("temporary database fault")
            return "duplicate_skipped"

        operation = AsyncMock(side_effect=first)
        with self.assertLogs(self.worker.logger, "WARNING"):
            await self.handle(operation)
        self.assertEqual(operation.await_count, 2)
        self.consumer.commit.assert_awaited_once_with({self.partition: 8})

    async def test_stop_during_database_failure_leaves_offset_pending(self):
        async def fail(_record):
            self.stop.set()
            raise OperationalError("temporary database fault")

        with self.assertLogs(self.worker.logger, "WARNING"):
            await self.handle(fail)
        self.consumer.commit.assert_not_awaited()

    async def test_invalid_event_retries_dead_letter_and_preserves_bytes(self):
        async def publish(_key, payload):
            self.consumer.commit.assert_not_awaited()
            if producer.publish_key.await_count == 1:
                raise OSError("temporary dead-letter failure")
            self.assertEqual(base64.b64decode(payload["value_base64"]), self.record.value)
            self.assertEqual(base64.b64decode(payload["key_base64"]), self.record.key)
            self.assertEqual(payload["source"], {"topic": "source", "partition": 1, "offset": 7, "timestamp_ms": 123})
            self.assertEqual(payload["headers"], [
                {"name": "header", "value_base64": "/w=="}, {"name": "null", "value_base64": None}
            ])
            self.assertTrue(payload["failure"]["errors"])

        producer = SimpleNamespace(
            delivery_pending=Mock(return_value=False), publish_key=AsyncMock(side_effect=publish)
        )
        with (
            patch.object(self.worker, "apply_order_event", AsyncMock()) as apply,
            self.assertLogs(self.worker.logger, "WARNING"),
        ):
            await self.handle(lambda record: self.worker.process_record("notifications", None, producer, record))
            apply.assert_not_awaited()
        self.assertEqual(producer.publish_key.await_count, 2)
        self.consumer.commit.assert_awaited_once_with({self.partition: 8})

    async def test_rebalance_before_commit_leaves_offset_pending(self):
        async def finish(_record):
            await self.assignment.on_partitions_revoked({self.partition})
            return "notification_persisted"

        with self.assertRaises(self.worker.CommitFailedError):
            await self.handle(finish)
        self.consumer.commit.assert_not_awaited()
