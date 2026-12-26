import asyncio
from unittest.mock import patch
from uuid import uuid4

import httpx2
from psycopg import OperationalError, sql
from psycopg.errors import CheckViolation
from redis.exceptions import ConnectionError

from app.core.db import connect, connection_options
from app.core.order_events import event_metadata
from app.main import app
from app.schemas.order_events import OrderStatusChangedEvent, OrderStatusChangedPayload
from app.services.delivery_assignment_jobs import claim_job, settle_unsuccessful_job
from app.services.delivery_assignments import AssignmentClaimLost, assign_order
from app.services.order_event_consumers import apply_order_event
from app.workers.delivery_assignment_worker import process_one
from database.setup_db import setup_database
from tests.test_orders import OrderTestCase


class DeliveryJobTests(OrderTestCase):
    latitude = -39.2
    longitude = -140.1

    @classmethod
    def setUpClass(cls):
        schema = f"delivery_jobs_test_{uuid4().hex}"
        with connect() as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

        def drop_schema():
            with connect() as connection:
                connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

        cls.addClassCleanup(drop_schema)
        options = {**connection_options(), "options": f"-c search_path={schema}"}
        cls.enterClassContext(patch("app.core.db.connection_options", return_value=options))
        cls.enterClassContext(patch("app.main.connection_options", return_value=options))
        setup_database()

    def setUp(self):
        self.event_ids = []
        self.partner_ids = []
        super().setUp()
        with connect() as connection:
            connection.execute(
                "UPDATE restaurants SET latitude = %s, longitude = %s WHERE id = %s",
                (self.latitude, self.longitude, self.restaurant_id),
            )

    def delete_fixtures(self):
        with connect() as connection:
            connection.execute(
                "DELETE FROM processed_events WHERE consumer_name = 'delivery-assignment' AND event_id = ANY(%s)",
                (self.event_ids,),
            )
            for table in ("delivery_assignment_jobs", "delivery_assignments"):
                connection.execute(
                    sql.SQL("DELETE FROM {} WHERE order_id IN (SELECT id FROM orders WHERE customer_id = ANY(%s))")
                    .format(sql.Identifier(table)),
                    (self.customer_ids,),
                )
            connection.execute("DELETE FROM delivery_partners WHERE id = ANY(%s)", (self.partner_ids,))
        super().delete_fixtures()

    def ready_order(self):
        order_id = self.place_order()["id"]
        for previous, status in (("PLACED", "ACCEPTED"), ("ACCEPTED", "PREPARING"), ("PREPARING", "READY")):
            self.transition(order_id, previous, status)
        return order_id

    def transition(self, order_id, previous, status):
        response = self.client.patch(f"/orders/{order_id}/status", json={
            "expected_status": previous, "status": status,
        }, headers=self.status_headers(order_id, status))
        self.assertEqual(response.status_code, 200, response.text)

    def advance_legacy_order(self, order_id):
        # Model an old order that advanced before rider authorization existed.
        with connect() as connection:
            connection.execute("UPDATE orders SET status = 'OUT_FOR_DELIVERY' WHERE id = %s", (order_id,))

    def event(self, order_id, previous="PREPARING", status="READY"):
        event = OrderStatusChangedEvent(
            **event_metadata(order_id), payload=OrderStatusChangedPayload(previous_status=previous, status=status),
        )
        self.event_ids.append(event.event_id)
        return event

    def consume(self, event):
        return self.client.portal.call(apply_order_event, app.state.db_pool, "delivery-assignment", event)

    def partner(self, latitude_offset=0.0):
        with connect() as connection:
            partner_id = connection.execute(
                """
                INSERT INTO delivery_partners
                    (name, availability, latitude, longitude, location_updated_at)
                VALUES ('Job test courier', 'AVAILABLE', %s, %s, clock_timestamp())
                RETURNING id
                """,
                (self.latitude + latitude_offset, self.longitude),
            ).fetchone()[0]
        self.partner_ids.append(partner_id)
        return partner_id

    def job(self, order_id):
        with connect() as connection:
            return connection.execute(
                "SELECT state, attempts, claim_token, finished_at FROM delivery_assignment_jobs WHERE order_id = %s",
                (order_id,),
            ).fetchone()

    def make_due(self, order_id):
        with connect() as connection:
            connection.execute(
                "UPDATE delivery_assignment_jobs SET next_attempt_at = clock_timestamp() WHERE order_id = %s",
                (order_id,),
            )

    def run_one(self):
        return self.client.portal.call(process_one, app.state.db_pool, app.state.redis_client, 30, 2, 4)

    def assignment_count(self, order_ids):
        with connect() as connection:
            return connection.execute(
                """
                SELECT COUNT(*), COUNT(DISTINCT partner_id)
                FROM delivery_assignments
                WHERE order_id = ANY(%s) AND completed_at IS NULL
                """,
                (order_ids,),
            ).fetchone()

    def test_duplicate_unrelated_and_outdated_events(self):
        order_id = self.ready_order()
        event = self.event(order_id)

        async def consume_copies():
            return await asyncio.gather(*(
                apply_order_event(app.state.db_pool, "delivery-assignment", event) for _ in range(6)
            ))

        self.assertCountEqual(self.client.portal.call(consume_copies), [True] + [False] * 5)
        self.assertTrue(self.consume(self.event(order_id)))
        self.assertIsNone(self.consume(self.event(order_id, previous="ACCEPTED", status="PREPARING")))
        self.assertEqual(self.job(order_id), ("PENDING", 0, None, None))
        outdated = self.ready_order()
        self.advance_legacy_order(outdated)
        self.assertTrue(self.consume(self.event(outdated)))
        self.assertIsNone(self.job(outdated))
        self.assertTrue(self.consume(self.event(2**63 - 1)))

    def test_enqueue_failure_rolls_back_processed_event(self):
        order_id = self.ready_order()
        event = self.event(order_id)
        constraint = sql.SQL("order_id <> {}").format(sql.Literal(order_id))
        with self.reject_write("delivery_assignment_jobs", constraint), self.assertRaises(CheckViolation):
            self.consume(event)
        self.assertIsNone(self.job(order_id))
        self.assertTrue(self.consume(event))

    def test_pending_job_retries_then_assigns_and_redis_failure_falls_back(self):
        order_id = self.ready_order()
        self.consume(self.event(order_id))
        for attempt, delay in enumerate((2, 4, 4), start=1):
            self.assertTrue(self.run_one())
            self.assertEqual(self.job(order_id), ("PENDING", attempt, None, None))
            self.assertFalse(self.run_one())
            with connect() as connection:
                seconds = connection.execute(
                    """
                    SELECT EXTRACT(epoch FROM next_attempt_at - clock_timestamp())
                    FROM delivery_assignment_jobs WHERE order_id = %s
                    """,
                    (order_id,),
                ).fetchone()[0]
            self.assertTrue(0 < seconds <= delay)
            self.make_due(order_id)
        self.partner()
        with patch.object(app.state.redis_client, "geosearch", side_effect=ConnectionError("test outage")):
            self.assertTrue(self.run_one())
        self.assertEqual(self.job(order_id)[:3], ("COMPLETED", 4, None))
        self.assertEqual(self.assignment_count([order_id]), (1, 1))

    def test_abandoned_claim_recovers_and_old_token_is_fenced(self):
        order_id = self.ready_order()
        self.consume(self.event(order_id))
        self.partner()

        async def reclaim():
            pool = app.state.db_pool
            old = await claim_job(pool)
            self.assertIsNone(await claim_job(pool))
            self.make_due(order_id)
            new = await claim_job(pool)
            self.assertNotEqual(new["claim_token"], old["claim_token"])
            with self.assertRaises(AssignmentClaimLost):
                await assign_order(pool, None, order_id, 30, claim_token=old["claim_token"])
            await settle_unsuccessful_job(pool, old, "late retry", 2)
            await assign_order(pool, None, order_id, 30, claim_token=new["claim_token"])
            self.assertIsNone(await claim_job(pool))

        self.client.portal.call(reclaim)
        self.assertEqual(self.job(order_id)[:3], ("COMPLETED", 2, None))
        self.assertEqual(self.assignment_count([order_id]), (1, 1))

    def test_database_failure_after_claim_recovers(self):
        order_id = self.ready_order()
        self.consume(self.event(order_id))
        self.partner()
        with patch("app.workers.delivery_assignment_worker.assign_order", side_effect=OperationalError("test outage")):
            with self.assertRaises(OperationalError):
                self.run_one()
        self.assertEqual(self.job(order_id)[:2], ("PROCESSING", 1))
        self.make_due(order_id)
        self.assertTrue(self.run_one())
        self.assertEqual(self.job(order_id)[:3], ("COMPLETED", 2, None))

    def test_order_leaving_ready_stops_retries(self):
        order_id = self.ready_order()
        self.consume(self.event(order_id))
        self.advance_legacy_order(order_id)
        self.assertTrue(self.run_one())
        self.assertEqual(self.job(order_id)[:3], ("SKIPPED", 1, None))
        self.assertEqual(self.assignment_count([order_id]), (0, 0))
        self.assertFalse(self.run_one())

    def test_workers_and_manual_request_compete(self):
        order_ids = [self.ready_order() for _ in range(4)]
        for order_id in order_ids:
            self.consume(self.event(order_id))
        for offset in (0, 0.01, 0.02, 0.03):
            self.partner(offset)

        async def compete():
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://testserver") as client:
                async def run():
                    while await process_one(app.state.db_pool, app.state.redis_client, 30, 2, 4):
                        pass

                results = await asyncio.gather(
                    client.post(f"/orders/{order_ids[0]}/assignment", headers=self.admin_headers), run(), run(), run(), run(),
                )
                return results[0].status_code

        self.assertIn(self.client.portal.call(compete), (201, 409))
        self.assertEqual(self.assignment_count(order_ids), (4, 4))
        self.assertTrue(all(self.job(order_id)[0] == "COMPLETED" for order_id in order_ids))

    def test_assignment_and_job_completion_roll_back_together(self):
        order_id = self.ready_order()
        self.consume(self.event(order_id))
        partner = self.partner()
        constraint = sql.SQL("order_id <> {} OR state <> 'COMPLETED'").format(sql.Literal(order_id))
        with self.reject_write("delivery_assignment_jobs", constraint), self.assertRaises(CheckViolation):
            self.run_one()
        self.assertEqual(self.assignment_count([order_id]), (0, 0))
        self.assertEqual(self.client.get(f"/delivery-partners/{partner}", headers=self.admin_headers).json()["availability"], "AVAILABLE")
        self.make_due(order_id)
        self.assertTrue(self.run_one())
        self.assertEqual(self.job(order_id)[:3], ("COMPLETED", 2, None))
