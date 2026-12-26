import json
import os
import sys
import unittest
from datetime import timedelta
from unittest.mock import patch

from psycopg import sql
from psycopg.errors import CheckViolation
from pydantic import ValidationError

from app.core.db import connect
from app.core.order_events import event_metadata
from app.core.outbox import enqueue_order_placed
from app.schemas.order_events import ORDER_EVENT_ADAPTER, OrderPlacedEvent, OrderPlacedPayload
from tests.test_orders import OrderTestCase


class OrderEventSchemaTests(unittest.TestCase):
    def test_serialization_round_trip_uses_uuid_utc_and_version(self):
        payload = OrderPlacedPayload(customer_id=2, restaurant_id=3, total_price_paise=500, source="direct")
        event = OrderPlacedEvent(**event_metadata(1), payload=payload)
        encoded = event.model_dump_json()
        self.assertEqual(ORDER_EVENT_ADAPTER.validate_json(encoded), event)
        self.assertEqual(event.event_id.version, 4)
        self.assertNotEqual(event.event_id, event_metadata(1)["event_id"])
        self.assertEqual(event.occurred_at.utcoffset(), timedelta(0))
        self.assertEqual(json.loads(encoded)["schema_version"], 1)
        invalid = json.loads(encoded)
        del invalid["event_id"]
        with self.assertRaises(ValidationError):
            ORDER_EVENT_ADAPTER.validate_python(invalid)


class OrderEventTestCase(OrderTestCase):
    enabled = "true"

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"KAFKA_ORDER_EVENTS_ENABLED": self.enabled}))
        self.enterContext(patch.dict(sys.modules, {"aiokafka": None}))
        super().setUp()

    def delete_fixtures(self):
        with connect() as connection:
            connection.execute(
                """
                DELETE FROM outbox_events
                WHERE order_id IN (SELECT id FROM orders WHERE customer_id = ANY(%s))
                """,
                (self.customer_ids,),
            )
        super().delete_fixtures()

    def read_events(self):
        with connect() as connection:
            rows = connection.execute(
                """
                SELECT outbox_events.payload
                FROM outbox_events
                JOIN orders ON orders.id = outbox_events.order_id
                WHERE orders.customer_id = ANY(%s)
                ORDER BY outbox_events.id
                """,
                (self.customer_ids,),
            ).fetchall()
        return [ORDER_EVENT_ADAPTER.validate_python(payload) for (payload,) in rows]


class OrderEventTests(OrderEventTestCase):
    def test_direct_order_and_checkout_enqueue_once(self):
        direct = self.place_order()
        customer = self.customer_ids[0]
        self.assertEqual(self.client.post(
            f"/customers/{customer}/cart/items", json={"menu_item_id": self.item_ids[0], "quantity": 1}
        ).status_code, 200)
        checkout_path = f"/customers/{customer}/cart/checkout"
        self.assertEqual(self.client.post(checkout_path, json={"payment_outcome": "FAILURE"}).status_code, 402)
        checkout = self.client.post(checkout_path, json={"payment_outcome": "SUCCESS"})
        self.assertEqual(checkout.status_code, 201)
        self.assertEqual(self.client.post(checkout_path, json={"payment_outcome": "SUCCESS"}).status_code, 409)
        events = self.read_events()
        self.assertEqual([event.order_id for event in events], [direct["id"], checkout.json()["order"]["id"]])
        self.assertEqual([event.payload.source for event in events], ["direct", "checkout"])

    def test_rejected_and_rolled_back_orders_leave_no_event(self):
        rejected = self.client.post("/orders", json=self.order_payload(restaurant_id=2**63 - 1))
        self.assertEqual(rejected.status_code, 404)
        initial = self.stocks()
        constraint = sql.SQL("menu_item_id <> {}").format(sql.Literal(self.item_ids[1]))
        with self.reject_write("order_items", constraint), self.assertRaises(CheckViolation):
            self.client.post("/orders", json=self.order_payload())
        self.assertEqual(self.stocks(), initial)
        self.assertEqual(self.read_events(), [])

    def test_rolled_back_checkout_leaves_no_event(self):
        customer = self.customer_ids[0]
        cart_path = f"/customers/{customer}/cart"
        self.assertEqual(self.client.post(
            f"{cart_path}/items", json={"menu_item_id": self.item_ids[0], "quantity": 1}
        ).status_code, 200)
        initial = self.stocks()
        constraint = sql.SQL("customer_id <> {}").format(sql.Literal(customer))
        with self.reject_write("payments", constraint), self.assertRaises(CheckViolation):
            self.client.post(f"{cart_path}/checkout", json={"payment_outcome": "SUCCESS"})
        self.assertEqual(self.client.get(cart_path).json()["items"][0]["quantity"], 1)
        self.assertEqual(self.stocks(), initial)
        self.assertEqual(self.read_events(), [])

    def test_status_changes_include_cancellation_without_duplicate_events(self):
        order = self.place_order()
        path = f"/orders/{order['id']}/status"
        for expected, status, http_status in [
            ("PLACED", "READY", 409),
            ("PLACED", "ACCEPTED", 200),
            ("ACCEPTED", "CANCELLED", 200),
            ("ACCEPTED", "CANCELLED", 409),
        ]:
            response = self.client.patch(
                path, json={"expected_status": expected, "status": status},
                headers=self.status_headers(order["id"], status),
            )
            self.assertEqual(response.status_code, http_status)
        self.assertEqual(
            [(event.payload.previous_status, event.payload.status) for event in self.read_events()[1:]],
            [("PLACED", "ACCEPTED"), ("ACCEPTED", "CANCELLED")],
        )

    def test_failure_after_outbox_insert_rolls_back_order_inventory_and_event(self):
        inserted = []

        async def enqueue_then_fail(cursor, order, source):
            await enqueue_order_placed(cursor, order, source)
            await cursor.execute("SELECT order_id FROM outbox_events WHERE order_id = %s", (order["id"],))
            inserted.append((await cursor.fetchone())["order_id"])
            raise RuntimeError("abort after insert")

        initial = self.stocks()
        with patch("app.services.orders.enqueue_order_placed", side_effect=enqueue_then_fail):
            with self.assertRaisesRegex(RuntimeError, "abort after insert"):
                self.place_order()
        self.assertEqual(len(inserted), 1)
        with connect() as connection:
            self.assertFalse(connection.execute("SELECT 1 FROM orders WHERE id = %s", inserted).fetchone())
            self.assertFalse(connection.execute(
                "SELECT 1 FROM outbox_events WHERE order_id = %s", inserted
            ).fetchone())
        self.assertEqual(self.stocks(), initial)

    def test_enabled_app_commits_orders_without_kafka_client(self):
        self.assertEqual(self.client.get("/health").status_code, 200)
        order = self.place_order()
        self.assertEqual(self.client.get(f"/orders/{order['id']}").json(), order)
        with connect() as connection:
            state = connection.execute(
                "SELECT published_at, attempt_count FROM outbox_events WHERE order_id = %s",
                (order["id"],),
            ).fetchone()
        self.assertEqual(state, (None, 0))


class DisabledOrderEventTests(OrderEventTestCase):
    enabled = "false"

    def test_disabled_orders_do_not_enqueue(self):
        self.place_order()
        self.assertEqual(self.read_events(), [])
