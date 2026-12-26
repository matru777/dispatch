import asyncio
import unittest
from pathlib import Path
from uuid import uuid4

from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from prometheus_client import REGISTRY

from app.core.db import connect, connection_options
from app.core.order_events import event_metadata
from app.core.outbox import enqueue_event, relay_one
from app.schemas.order_events import OrderPlacedEvent, OrderPlacedPayload


MIGRATION = Path(__file__).resolve().parents[1] / "database" / "0043_outbox_events.sql"


class OutboxRelayTests(unittest.TestCase):
    def setUp(self):
        self.schema = f"outbox_test_{uuid4().hex}"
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
            async with AsyncConnectionPool(kwargs=options, min_size=1, max_size=2, open=False) as pool:
                await scenario(pool)
        asyncio.run(run(), loop_factory=asyncio.SelectorEventLoop)

    async def enqueue(self, pool, order_id):
        event = OrderPlacedEvent(
            **event_metadata(order_id),
            payload=OrderPlacedPayload(customer_id=1, restaurant_id=1, total_price_paise=500, source="direct"),
        )
        async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
            await enqueue_event(cursor, event)
        return str(event.event_id)

    def test_two_workers_skip_claimed_rows_and_keep_order_head_first(self):
        async def scenario(pool):
            first = await self.enqueue(pool, 1)
            later = await self.enqueue(pool, 1)
            other = await self.enqueue(pool, 2)
            claimed = asyncio.Event()
            release = asyncio.Event()
            deliveries = []

            async def hold_publish(order_id, payload):
                deliveries.append((order_id, payload["event_id"]))
                claimed.set()
                await release.wait()

            async def publish(order_id, payload):
                deliveries.append((order_id, payload["event_id"]))

            worker = asyncio.create_task(relay_one(pool, hold_publish))
            try:
                await asyncio.wait_for(claimed.wait(), 1)
                self.assertTrue(await relay_one(pool, publish))
                self.assertFalse(await relay_one(pool, publish))
            finally:
                release.set()
                await worker
            self.assertTrue(await relay_one(pool, publish))
            self.assertEqual(deliveries, [(1, first), (2, other), (1, later)])

        self.run_with_pool(scenario)

    def test_retry_is_scheduled_capped_and_keeps_the_same_payload(self):
        async def scenario(pool):
            def outcome(result):
                return REGISTRY.get_sample_value("dispatch_outbox_results_total", {"result": result}) or 0

            retries, published = outcome("retry"), outcome("published")
            event_id = await self.enqueue(pool, 1)
            deliveries = []

            async def fail(_order_id, payload):
                deliveries.append(payload)
                raise OSError("broker unavailable")

            async def succeed(_order_id, payload):
                deliveries.append(payload)

            with self.assertLogs("app.core.outbox", "WARNING"):
                self.assertTrue(await relay_one(pool, fail))
            self.assertEqual((outcome("retry"), outcome("published")), (retries + 1, published))
            async with pool.connection() as connection:
                cursor = await connection.execute(
                    """
                    SELECT published_at, attempt_count, last_error, next_retry_at > NOW()
                    FROM outbox_events WHERE event_id = %s
                    """,
                    (event_id,),
                )
                self.assertEqual(await cursor.fetchone(), (None, 1, "broker unavailable", True))
                await connection.execute(
                    "UPDATE outbox_events SET attempt_count = 10, next_retry_at = NOW()"
                )
            with self.assertLogs("app.core.outbox", "WARNING") as logs:
                self.assertTrue(await relay_one(pool, fail))
            self.assertIn("retry in 60s", logs.output[0])
            self.assertFalse(await relay_one(pool, succeed))
            async with pool.connection() as connection:
                await connection.execute("UPDATE outbox_events SET next_retry_at = NOW()")
            self.assertTrue(await relay_one(pool, succeed))
            self.assertEqual((outcome("retry"), outcome("published")), (retries + 2, published + 1))
            self.assertEqual(deliveries, [deliveries[0]] * 3)
            self.assertEqual(deliveries[0]["event_id"], event_id)
            async with pool.connection() as connection:
                cursor = await connection.execute(
                    "SELECT published_at IS NOT NULL, attempt_count, last_error FROM outbox_events"
                )
                self.assertEqual(await cursor.fetchone(), (True, 12, None))

        self.run_with_pool(scenario)

    def test_interruption_after_send_leaves_row_pending_for_replay(self):
        async def scenario(pool):
            event_id = await self.enqueue(pool, 1)
            deliveries = []

            async def send_then_crash(_order_id, payload):
                deliveries.append(payload["event_id"])
                raise RuntimeError("relay interrupted before database mark")

            async def resend(_order_id, payload):
                deliveries.append(payload["event_id"])

            with self.assertRaisesRegex(RuntimeError, "relay interrupted"):
                await relay_one(pool, send_then_crash)
            async with pool.connection() as connection:
                cursor = await connection.execute("SELECT published_at, attempt_count FROM outbox_events")
                self.assertEqual(await cursor.fetchone(), (None, 0))
            self.assertTrue(await relay_one(pool, resend))
            self.assertFalse(await relay_one(pool, resend))
            self.assertEqual(deliveries, [event_id, event_id])

        self.run_with_pool(scenario)
