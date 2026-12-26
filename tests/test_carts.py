from unittest.mock import patch

from psycopg import sql
from psycopg.errors import CheckViolation

from app.core.db import connect
from app.services.orders import insert_order
from tests.test_orders import MISSING_ID, OrderTestCase


class CartIntegrationTests(OrderTestCase):
    @property
    def cart_path(self):
        return f"/customers/{self.customer_ids[0]}/cart"

    def cart(self):
        response = self.client.get(self.cart_path)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def add_item(self, item_id, quantity):
        response = self.client.post(
            f"{self.cart_path}/items", json={"menu_item_id": item_id, "quantity": quantity}
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def checkout(self, outcome="SUCCESS"):
        return self.client.post(f"{self.cart_path}/checkout", json={"payment_outcome": outcome})

    def payment_rows(self):
        with connect() as connection:
            return connection.execute(
                "SELECT id, order_id, amount_paise, status FROM payments WHERE customer_id = %s ORDER BY id",
                (self.customer_ids[0],),
            ).fetchall()

    def refund_rows(self):
        with connect() as connection:
            return connection.execute(
                "SELECT r.payment_id, r.amount_paise FROM payment_refunds AS r "
                "JOIN payments AS p ON p.id = r.payment_id WHERE p.customer_id = %s ORDER BY r.payment_id",
                (self.customer_ids[0],),
            ).fetchall()

    def assert_no_orders(self):
        response = self.client.get(f"/customers/{self.customer_ids[0]}/orders")
        self.assertEqual((response.status_code, response.json()), (200, []))

    def race_cart(self, requests):
        return self.concurrent_requests(
            "SELECT customer_id FROM carts WHERE customer_id = %s FOR UPDATE", self.customer_ids[0], requests
        )

    def assert_race_statuses(self, label, race, expected):
        responses, pids, elapsed = race
        codes = [response.status_code for response in responses]
        print(f"{label}: backends {pids} waited, HTTP {codes}, {elapsed:.3f}s from lock release", flush=True)
        self.assertEqual(sorted(codes), expected, [response.text for response in responses])
        return responses

    def test_cart_operations_use_live_prices_and_preserve_stock(self):
        empty = self.cart()
        self.assertEqual(empty, {"customer_id": self.customer_ids[0], "restaurant_id": None,
                                 "items": [], "total_price_paise": 0})
        first, second = self.item_ids
        added = self.add_item(first, 2)
        self.assertEqual(added["items"], [{"menu_item_id": first, "name": "Masala Dosa",
                                           "quantity": 2, "unit_price_paise": 12500}])
        self.assertEqual(self.add_item(first, 1)["total_price_paise"], 37500)
        self.assertEqual(self.add_item(second, 2)["total_price_paise"], 47500)
        path = f"{self.cart_path}/items/{first}"
        updated = self.client.patch(path, json={"quantity": 4})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["total_price_paise"], 60000)
        with connect() as connection:
            connection.execute("UPDATE menu_items SET price_paise = 15000 WHERE id = %s", (first,))
        self.assertEqual(self.cart()["total_price_paise"], 70000)
        removed = self.client.delete(path)
        self.assertEqual((removed.status_code, removed.json()["total_price_paise"]), (200, 10000))
        last = self.client.delete(f"{self.cart_path}/items/{second}")
        self.assertEqual((last.status_code, last.json()), (200, empty))
        self.assertEqual(self.stocks(), [20, 20])

    def test_cart_validation_and_restaurant_switch(self):
        items_path = f"{self.cart_path}/items"
        self.assertEqual(self.client.get(f"/customers/{MISSING_ID}/cart").status_code, 403)
        self.assertEqual(self.client.post(items_path, json={"menu_item_id": MISSING_ID, "quantity": 1}).status_code, 404)
        for quantity in (0, True, 2**31):
            with self.subTest(quantity=quantity):
                response = self.client.post(items_path, json={"menu_item_id": self.item_ids[0], "quantity": quantity})
                self.assertEqual(response.status_code, 422)
        missing_path = f"{items_path}/{self.item_ids[1]}"
        self.assertEqual(self.client.patch(missing_path, json={"quantity": 2}).status_code, 404)
        self.assertEqual(self.client.delete(missing_path).status_code, 404)

        self.add_item(self.item_ids[0], 2**31 - 1)
        too_many = self.client.post(items_path, json={"menu_item_id": self.item_ids[0], "quantity": 1})
        self.assertEqual(too_many.status_code, 422)
        self.assertEqual(self.cart()["items"][0]["quantity"], 2**31 - 1)
        with connect() as connection:
            other_id, other_restaurant = connection.execute(
                "SELECT id, restaurant_id FROM menu_items WHERE restaurant_id <> %s ORDER BY id LIMIT 1",
                (self.restaurant_id,),
            ).fetchone()
        other = self.client.post(items_path, json={"menu_item_id": other_id, "quantity": 1})
        self.assertEqual(other.status_code, 409)
        self.assertEqual(self.client.delete(f"{items_path}/{self.item_ids[0]}").status_code, 200)
        self.assertEqual(self.add_item(other_id, 1)["restaurant_id"], other_restaurant)

    def test_checkout_commits_order_payment_history_and_clears_cart(self):
        self.add_item(self.item_ids[0], 2)
        self.add_item(self.item_ids[1], 3)
        response = self.checkout()
        self.assertEqual(response.status_code, 201, response.text)
        order, payment = response.json()["order"], response.json()["payment"]
        self.assertEqual(order["total_price_paise"], 40000)
        self.assertEqual(self.payment_rows(), [(payment["id"], order["id"], 40000, "SUCCEEDED")])
        self.assertEqual(self.client.get(f"/orders/{order['id']}").json(), order)
        self.assertEqual(self.client.get(f"/orders/{order['id']}/history").json(),
                         [{"status": "PLACED", "changed_at": order["created_at"]}])
        self.assertEqual(self.stocks(), [18, 17])
        self.assertEqual(self.cart()["items"], [])
        with connect() as connection:
            self.assertEqual(connection.execute(
                "SELECT restaurant_id FROM carts WHERE customer_id = %s", (self.customer_ids[0],)
            ).fetchone(), (None,))
        self.assertEqual(self.checkout().status_code, 409)

    def test_payment_decline_keeps_cart_and_stock(self):
        before = self.add_item(self.item_ids[0], 2)
        response = self.checkout("FAILURE")
        self.assertEqual(response.status_code, 402, response.text)
        self.assertIsNone(response.json()["order"])
        payment = response.json()["payment"]
        self.assertEqual(self.payment_rows(), [(payment["id"], None, 25000, "DECLINED")])
        self.assertEqual(self.cart(), before)
        self.assertEqual(self.stocks(), [20, 20])
        self.assert_no_orders()

    def test_inventory_conflict_rolls_back_partial_checkout(self):
        self.set_stocks(5, 2)
        self.add_item(self.item_ids[0], 2)
        before = self.add_item(self.item_ids[1], 3)
        response = self.checkout()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"detail": f"Insufficient inventory for menu item {self.item_ids[1]}"})
        self.assertEqual(self.cart(), before)
        self.assertEqual(self.stocks(), [5, 2])
        self.assertEqual(self.payment_rows(), [])
        self.assert_no_orders()

    def test_forced_cart_clear_failure_rolls_back_every_checkout_write(self):
        self.add_item(self.item_ids[0], 2)
        before = self.add_item(self.item_ids[1], 3)
        condition = sql.SQL("customer_id <> {} OR restaurant_id IS NOT NULL").format(sql.Literal(self.customer_ids[0]))
        with self.reject_write("carts", condition) as name, patch("app.services.carts.insert_order", wraps=insert_order) as insert:
            with self.assertRaises(CheckViolation) as failure:
                self.checkout()
            self.assertEqual(failure.exception.diag.constraint_name, name)
            insert.assert_awaited_once()
            self.assertEqual(self.cart(), before)
            self.assertEqual(self.stocks(), [20, 20])
            self.assertEqual(self.payment_rows(), [])
            self.assert_no_orders()
        self.assertEqual(self.checkout().status_code, 201)

    def test_concurrent_checkout_buys_cart_once(self):
        self.add_item(self.item_ids[0], 2)
        request = ("POST", f"{self.cart_path}/checkout", {"payment_outcome": "SUCCESS"})
        responses = self.assert_race_statuses("checkout vs checkout", self.race_cart([request, request]), [201, 409])
        rejected = next(response for response in responses if response.status_code == 409)
        self.assertEqual(rejected.json(), {"detail": "Cart is empty"})
        self.assertEqual(len(self.payment_rows()), 1)
        self.assertEqual(len(self.client.get(f"/customers/{self.customer_ids[0]}/orders").json()), 1)
        self.assertEqual(self.cart()["items"], [])
        self.assertEqual(self.stocks(), [18, 20])
        print("One order, one payment, 2 units sold, and empty cart", flush=True)

    def test_concurrent_cart_modifications_keep_both_additions(self):
        self.add_item(self.item_ids[0], 1)
        requests = [("POST", f"{self.cart_path}/items", {"menu_item_id": self.item_ids[0], "quantity": qty})
                    for qty in (2, 3)]
        self.assert_race_statuses("cart add vs cart add", self.race_cart(requests), [200, 200])
        self.assertEqual(self.cart()["items"][0]["quantity"], 6)
        self.assertEqual(self.stocks(), [20, 20])
        print("Cart quantity 6, inventory unchanged", flush=True)

    def test_concurrent_first_adds_create_one_persistent_cart(self):
        requests = [("POST", f"{self.cart_path}/items", {"menu_item_id": self.item_ids[0], "quantity": qty})
                    for qty in (2, 3)]
        race = self.concurrent_requests(
            "SELECT id FROM customers WHERE id = %s FOR UPDATE", self.customer_ids[0], requests
        )
        self.assert_race_statuses("first cart add vs first cart add", race, [200, 200])
        self.assertEqual(self.cart()["items"][0]["quantity"], 5)
        with connect() as connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM carts WHERE customer_id = %s", (self.customer_ids[0],)
            ).fetchone(), (1,))
        self.assertEqual(self.stocks(), [20, 20])
        print("One persistent cart, quantity 5, inventory unchanged", flush=True)

    def test_concurrent_checkout_and_cart_edit_preserve_all_quantities(self):
        self.add_item(self.item_ids[0], 1)
        requests = [
            ("POST", f"{self.cart_path}/checkout", {"payment_outcome": "SUCCESS"}),
            ("POST", f"{self.cart_path}/items", {"menu_item_id": self.item_ids[0], "quantity": 1}),
        ]
        responses = self.assert_race_statuses("checkout vs cart add", self.race_cart(requests), [200, 201])
        quantity_bought = responses[0].json()["order"]["items"][0]["quantity"]
        remaining = sum(item["quantity"] for item in self.cart()["items"])
        self.assertIn((quantity_bought, remaining), [(1, 1), (2, 0)])
        self.assertEqual(self.stocks(), [20 - quantity_bought, 20])
        self.assertEqual(len(self.payment_rows()), 1)
        print(f"Bought {quantity_bought}, cart retained {remaining}, stock {self.stocks()}", flush=True)

    def test_concurrent_paid_cancellation_refunds_once_and_supports_unpaid_orders(self):
        self.add_item(self.item_ids[0], 2)
        result = self.checkout().json()
        order_id = result["order"]["id"]
        request = ("PATCH", f"/orders/{order_id}/status", {"expected_status": "PLACED", "status": "CANCELLED"})
        self.assert_race_statuses(
            "paid cancellation vs paid cancellation",
            self.concurrent_requests("SELECT id FROM orders WHERE id = %s FOR UPDATE", order_id, [request, request]),
            [200, 409],
        )
        refund = [(result["payment"]["id"], 25000)]
        self.assertEqual(self.refund_rows(), refund)
        self.assertEqual(self.stocks(), [20, 20])
        self.assertEqual([event["status"] for event in self.client.get(f"/orders/{order_id}/history").json()],
                         ["PLACED", "CANCELLED"])
        print("One refund of 25000 paise, inventory restored to [20, 20]", flush=True)

        unpaid_id = self.place_order()["id"]
        unpaid = self.client.patch(f"/orders/{unpaid_id}/status", json=request[2])
        self.assertEqual(unpaid.status_code, 200, unpaid.text)
        self.assertEqual(self.refund_rows(), refund)
        self.assertEqual(self.stocks(), [20, 20])

    def test_failed_paid_cancellation_rolls_back_refund_and_stock(self):
        self.add_item(self.item_ids[0], 2)
        order_id = self.checkout().json()["order"]["id"]
        condition = sql.SQL("order_id <> {} OR status <> 'CANCELLED'").format(sql.Literal(order_id))
        with self.reject_write("order_status_history", condition) as name:
            with self.assertRaises(CheckViolation) as failure:
                self.client.patch(f"/orders/{order_id}/status", json={"expected_status": "PLACED", "status": "CANCELLED"})
            self.assertEqual(failure.exception.diag.constraint_name, name)
            self.assertEqual(self.refund_rows(), [])
            self.assertEqual(self.stocks(), [18, 20])
            self.assertEqual(self.client.get(f"/orders/{order_id}").json()["status"], "PLACED")
