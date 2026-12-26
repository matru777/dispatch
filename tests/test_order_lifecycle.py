from datetime import datetime
from uuid import uuid4

from psycopg import sql
from psycopg.errors import CheckViolation

from app.core.db import connect
from tests.test_orders import MISSING_ID, OrderTestCase


class OrderLifecycleTests(OrderTestCase):
    def change_status(self, order_id, expected, status):
        return self.client.patch(
            f"/orders/{order_id}/status", json={"expected_status": expected, "status": status},
            headers=self.status_headers(order_id, status),
        )

    def history(self, order_id):
        response = self.client.get(f"/orders/{order_id}/history")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def compete(self, order_id, expected, targets):
        responses, pids, elapsed = self.concurrent_requests(
            "SELECT id FROM orders WHERE id = %s FOR UPDATE",
            order_id,
            [("PATCH", f"/orders/{order_id}/status", {"expected_status": expected, "status": target})
             for target in targets],
        )
        self.assertEqual(sorted(response.status_code for response in responses), [200, 409],
                         [(response.status_code, response.text) for response in responses])
        winner = next(response.json()["status"] for response in responses if response.status_code == 200)
        print(
            f"{expected} -> {list(targets)}: backends {pids} waited, HTTP statuses "
            f"{[response.status_code for response in responses]}, winner {winner}, {elapsed:.3f}s from lock release",
            flush=True,
        )
        return winner

    def test_complete_lifecycle_and_history(self):
        initial_stock = self.stocks()
        order = self.place_order()
        order_id = order["id"]
        statuses = ["PLACED", "ACCEPTED", "PREPARING", "READY", "OUT_FOR_DELIVERY", "DELIVERED"]
        for previous, following in zip(statuses, statuses[1:]):
            if following == "OUT_FOR_DELIVERY":
                self.attach_rider(order_id)
            response = self.change_status(order_id, previous, following)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["status"], following)

        detail = self.client.get(f"/orders/{order_id}").json()
        self.assertEqual(detail, {**order, "status": "DELIVERED"})
        history = self.history(order_id)
        self.assertEqual([event["status"] for event in history], statuses)
        self.assertEqual(history[0]["changed_at"], order["created_at"])
        times = [datetime.fromisoformat(event["changed_at"]) for event in history]
        self.assertTrue(all(timestamp.utcoffset() is not None for timestamp in times))
        self.assertEqual(times, sorted(times))
        self.assertEqual(self.change_status(order_id, "DELIVERED", "CANCELLED").status_code, 409)
        self.assertEqual(self.history(order_id), history)
        self.assertEqual(self.stocks(), [initial_stock[0] - 2, initial_stock[1] - 3])

    def test_invalid_and_stale_transitions(self):
        order_id = self.place_order()["id"]
        self.assertEqual(self.change_status(order_id, "PLACED", "READY").status_code, 409)
        self.assertEqual(self.change_status(order_id, "PLACED", "ACCEPTED").status_code, 200)
        stale = self.change_status(order_id, "PLACED", "CANCELLED")
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json(), {"detail": "Expected status PLACED, found ACCEPTED"})
        self.assertEqual(self.change_status(order_id, "ACCEPTED", "PREPARING").status_code, 200)
        self.assertEqual(self.change_status(order_id, "PREPARING", "CANCELLED").status_code, 409)
        self.assertEqual([event["status"] for event in self.history(order_id)], ["PLACED", "ACCEPTED", "PREPARING"])
        self.assertEqual(self.stocks(), [18, 17])

    def test_unknown_status_and_missing_order(self):
        order_id = self.place_order()["id"]
        self.assertEqual(self.change_status(order_id, "PLACED", "UNKNOWN").status_code, 422)
        self.assertEqual(self.change_status(MISSING_ID, "PLACED", "ACCEPTED").status_code, 404)
        self.assertEqual(self.change_status(MISSING_ID, "PLACED", "READY").status_code, 404)
        self.assertEqual(self.client.get(f"/orders/{MISSING_ID}/history").status_code, 404)

    def test_database_rejects_unknown_status_on_order_and_history(self):
        order_id = self.place_order()["id"]
        for statement in (
            "UPDATE orders SET status = %s WHERE id = %s",
            "INSERT INTO order_status_history (status, order_id) VALUES (%s, %s)",
        ):
            with self.subTest(statement=statement):
                with self.assertRaises(CheckViolation), connect() as connection:
                    connection.execute(statement, ("UNKNOWN", order_id))
        self.assertEqual([event["status"] for event in self.history(order_id)], ["PLACED"])

    def test_concurrent_acceptance_and_cancellation_from_placed(self):
        order_id = self.place_order()["id"]
        winner = self.compete(order_id, "PLACED", ("ACCEPTED", "CANCELLED"))
        self.assertEqual(self.client.get(f"/orders/{order_id}").json()["status"], winner)
        self.assertEqual([event["status"] for event in self.history(order_id)], ["PLACED", winner])
        expected_stock = [20, 20] if winner == "CANCELLED" else [18, 17]
        self.assertEqual(self.stocks(), expected_stock)
        print(f"Competing placement transitions closed with stock {expected_stock} and one history event", flush=True)

    def test_concurrent_cancellations_restore_stock_once(self):
        order_id = self.place_order()["id"]
        self.assertEqual(self.change_status(order_id, "PLACED", "ACCEPTED").status_code, 200)
        self.assertEqual(self.stocks(), [18, 17])
        self.assertEqual(self.compete(order_id, "ACCEPTED", ("CANCELLED", "CANCELLED")), "CANCELLED")
        self.assertEqual(self.client.get(f"/orders/{order_id}").json()["status"], "CANCELLED")
        self.assertEqual([event["status"] for event in self.history(order_id)], ["PLACED", "ACCEPTED", "CANCELLED"])
        self.assertEqual(self.stocks(), [20, 20])
        self.assertEqual(self.change_status(order_id, "CANCELLED", "ACCEPTED").status_code, 409)
        print("Cancellation restored stock [18, 17] to [20, 20] with one CANCELLED event", flush=True)

    def test_cancellation_rolls_back_on_history_insert_failure(self):
        order = self.place_order()
        order_id = order["id"]
        initial_history = self.history(order_id)
        constraint_name = f"cancel_test_{uuid4().hex}"
        constraint = sql.Identifier(constraint_name)
        with connect() as connection:
            connection.execute(
                sql.SQL("ALTER TABLE order_status_history ADD CONSTRAINT {} "
                        "CHECK (order_id <> {} OR status <> 'CANCELLED') NOT VALID")
                .format(constraint, sql.Literal(order_id))
            )
        try:
            with self.assertRaises(CheckViolation) as failure:
                self.change_status(order_id, "PLACED", "CANCELLED")
            self.assertEqual(failure.exception.diag.constraint_name, constraint_name)
            self.assertEqual(self.client.get(f"/orders/{order_id}").json(), order)
            self.assertEqual(self.stocks(), [18, 17])
            self.assertEqual(self.history(order_id), initial_history)
        finally:
            with connect() as connection:
                connection.execute(sql.SQL("ALTER TABLE order_status_history DROP CONSTRAINT {}").format(constraint))

        self.assertEqual(self.change_status(order_id, "PLACED", "CANCELLED").status_code, 200)
        self.assertEqual(self.stocks(), [20, 20])
        self.assertEqual([event["status"] for event in self.history(order_id)], ["PLACED", "CANCELLED"])
