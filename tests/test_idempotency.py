from unittest.mock import patch

from psycopg import sql
from psycopg.errors import CheckViolation

from app.core.db import connect
from tests.test_order_events import OrderEventTestCase


class IdempotencyTests(OrderEventTestCase):
    headers = {"Idempotency-Key": "purchase-1"}

    def saved_responses(self):
        with connect() as connection:
            return connection.execute(
                """
                SELECT response_status, response_body
                FROM api_idempotency
                WHERE customer_id = %s
                """,
                (self.customer_ids[0],),
            ).fetchall()

    def assert_concurrent_purchase(self, path, payload, source):
        initial = self.stocks()
        requests = [("POST", path, payload)] * 2
        responses, _, elapsed = self.concurrent_requests(
            "SELECT id FROM menu_items WHERE id = %s FOR UPDATE",
            self.item_ids[0], requests, headers=self.headers,
        )
        self.assertEqual([response.status_code for response in responses], [201, 201])
        first, replay = [response.json() for response in responses]
        self.assertEqual(first, replay)
        self.assertEqual(self.saved_responses(), [(201, first)])
        order = first if source == "direct" else first["order"]
        self.assertEqual(self.client.get(f"/customers/{self.customer_ids[0]}/orders").json()[0]["id"], order["id"])
        self.assertEqual(len(self.client.get(f"/customers/{self.customer_ids[0]}/orders").json()), 1)
        self.assertEqual([(event.order_id, event.payload.source) for event in self.read_events()], [
            (order["id"], source),
        ])
        quantities = {item["menu_item_id"]: item["quantity"] for item in order["items"]}
        self.assertEqual(self.stocks(), [
            stock - quantities.get(item_id, 0) for item_id, stock in zip(self.item_ids, initial)
        ])
        print(f"Concurrent {source}: HTTP 201/201, one order and outbox row, {elapsed * 1000:.1f} ms after lock release")
        return first

    def cart_path(self):
        path = f"/customers/{self.customer_ids[0]}/cart"
        response = self.client.post(f"{path}/items", json={
            "menu_item_id": self.item_ids[0], "quantity": 2,
        })
        self.assertEqual(response.status_code, 200)
        return path

    def test_concurrent_direct_orders_share_one_result(self):
        self.assert_concurrent_purchase("/orders", self.order_payload(), "direct")

    def test_concurrent_checkout_pays_and_clears_once(self):
        cart = self.cart_path()
        path = f"{cart}/checkout"
        payload = {"payment_outcome": "SUCCESS"}
        result = self.assert_concurrent_purchase(path, payload, "checkout")
        self.assertEqual(self.client.get(cart).json()["items"], [])
        self.assertEqual(self.client.post(path, json=payload, headers=self.headers).json(), result)
        with connect() as connection:
            payments = connection.execute(
                "SELECT id FROM payments WHERE customer_id = %s", (self.customer_ids[0],)
            ).fetchall()
        self.assertEqual(payments, [(result["payment"]["id"],)])
        self.assertEqual(self.client.post(
            path, json={"payment_outcome": "FAILURE"}, headers=self.headers
        ).status_code, 409)

    def test_retry_after_lost_response_uses_saved_snapshot(self):
        payload = self.order_payload()
        with patch("app.api.orders.invalidate_menu", side_effect=RuntimeError("response lost")):
            with self.assertRaisesRegex(RuntimeError, "response lost"):
                self.client.post("/orders", json=payload, headers=self.headers)
        [(status, saved)] = self.saved_responses()
        self.assertEqual(self.client.patch(
            f"/orders/{saved['id']}/status", json={"expected_status": "PLACED", "status": "ACCEPTED"},
            headers=self.restaurant_headers,
        ).status_code, 200)
        payload["items"].reverse()
        response = self.client.post("/orders", json=payload, headers=self.headers)
        self.assertEqual((response.status_code, response.json()), (status, saved))
        self.assertEqual(response.json()["status"], "PLACED")
        self.assertEqual(len(self.read_events()), 2)

    def test_changed_payload_conflicts_and_customer_and_operation_scope_are_independent(self):
        first = self.client.post("/orders", json=self.order_payload(), headers=self.headers)
        payload = self.order_payload()
        payload["items"][0]["quantity"] += 1
        self.assertEqual(self.client.post("/orders", json=payload, headers=self.headers).status_code, 409)
        second = self.client.post(
            "/orders", json=self.order_payload(customer_id=self.customer_ids[1]),
            headers={**self.headers, **self.customer_headers[self.customer_ids[1]]},
        )
        checkout = self.client.post(
            f"{self.cart_path()}/checkout", json={"payment_outcome": "SUCCESS"}, headers=self.headers,
        )
        self.assertEqual([first.status_code, second.status_code, checkout.status_code], [201] * 3)
        self.assertEqual(len({first.json()["id"], second.json()["id"], checkout.json()["order"]["id"]}), 3)

    def test_failure_saving_response_rolls_back_all_writes_and_allows_retry(self):
        initial = self.stocks()
        constraint = sql.SQL("customer_id <> {} OR response_body IS NULL").format(
            sql.Literal(self.customer_ids[0])
        )
        with self.reject_write("api_idempotency", constraint), self.assertRaises(CheckViolation):
            self.client.post("/orders", json=self.order_payload(), headers=self.headers)
        self.assertEqual(self.stocks(), initial)
        self.assertEqual(self.saved_responses(), [])
        self.assertEqual(self.read_events(), [])
        self.assertEqual(self.client.get(f"/customers/{self.customer_ids[0]}/orders").json(), [])
        self.assertEqual(self.client.post(
            "/orders", json=self.order_payload(), headers=self.headers,
        ).status_code, 201)
        self.assertEqual(len(self.read_events()), 1)

    def test_declined_checkout_does_not_reserve_key(self):
        path = f"{self.cart_path()}/checkout"
        initial = self.stocks()
        self.assertEqual(self.client.post(
            path, json={"payment_outcome": "FAILURE"}, headers=self.headers,
        ).status_code, 402)
        self.assertEqual(self.stocks(), initial)
        self.assertEqual(self.saved_responses(), [])
        self.assertEqual(self.read_events(), [])
        self.assertEqual(self.client.post(
            path, json={"payment_outcome": "SUCCESS"}, headers=self.headers,
        ).status_code, 201)

    def test_key_validation_and_unkeyed_requests(self):
        payload = self.order_payload()
        for key in ("", "x" * 129, "with spaces"):
            self.assertEqual(self.client.post(
                "/orders", json=payload, headers={"Idempotency-Key": key},
            ).status_code, 422)
        self.assertEqual(self.saved_responses(), [])
        missing = self.client.post(
            "/orders", json=self.order_payload(customer_id=2**63 - 1), headers=self.headers,
        )
        self.assertEqual(missing.status_code, 403)
        first, second = (self.client.post("/orders", json=payload) for _ in range(2))
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertNotEqual(first.json()["id"], second.json()["id"])
        self.assertEqual(self.saved_responses(), [])
        self.assertEqual(self.client.post(
            "/orders", json=payload, headers={"Idempotency-Key": "x" * 128},
        ).status_code, 201)
