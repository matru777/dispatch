import asyncio
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from time import perf_counter
from uuid import uuid4

import httpx2
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.errors import CheckViolation, ForeignKeyViolation, UniqueViolation

from app.core.db import connect
from app.main import app
from tests.auth_fixtures import create_account, delete_account
from tests.test_pool import wait_until


MISSING_ID = 2**63 - 1


class OrderTestCase(unittest.TestCase):
    def setUp(self):
        token = uuid4().hex
        with connect() as connection:
            self.customer_ids = [
                connection.execute(
                    "INSERT INTO customers (name, email) VALUES (%s, %s) RETURNING id",
                    ("Order test customer", f"{token}-{number}@dispatch.example"),
                ).fetchone()[0]
                for number in (1, 2)
            ]
            self.restaurant_id = connection.execute(
                "INSERT INTO restaurants (name, cuisine) VALUES (%s, %s) RETURNING id",
                (f"Order test restaurant {token}", "Indian"),
            ).fetchone()[0]
            self.item_ids = [
                connection.execute(
                    "INSERT INTO menu_items (restaurant_id, name, price_paise) "
                    "VALUES (%s, %s, %s) RETURNING id",
                    (self.restaurant_id, name, price),
                ).fetchone()[0]
                for name, price in (("Masala Dosa", 12500), ("Filter Coffee", 5000))
            ]
        self.addCleanup(self.delete_fixtures)
        self.customer_headers = {customer: create_account("CUSTOMER", customer)[1] for customer in self.customer_ids}
        self.restaurant_headers = create_account("RESTAURANT", self.restaurant_id)[1]
        admin_id, self.admin_headers = create_account("ADMIN")
        self.addCleanup(delete_account, admin_id)
        self.rider_headers = {}
        self.client = self.enterContext(
            TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop})
        )
        self.client.headers.update(self.customer_headers[self.customer_ids[0]])

    def status_headers(self, order_id, status):
        if status == "CANCELLED":
            return self.customer_headers[self.customer_ids[0]]
        if status in {"OUT_FOR_DELIVERY", "DELIVERED"}:
            with connect() as connection:
                assignment = connection.execute(
                    "SELECT partner_id FROM delivery_assignments WHERE order_id = %s", (order_id,),
                ).fetchone()
            return self.rider_headers[assignment[0]]
        return self.restaurant_headers

    def attach_rider(self, order_id):
        with connect() as connection:
            rider = connection.execute(
                "INSERT INTO delivery_partners (name, availability) VALUES ('Lifecycle fixture', 'BUSY') RETURNING id"
            ).fetchone()[0]
            connection.execute(
                "INSERT INTO delivery_assignments (order_id, partner_id) VALUES (%s, %s)", (order_id, rider),
            )
        self.rider_headers[rider] = create_account("DELIVERY_PARTNER", rider)[1]

        def remove_rider():
            with connect() as connection:
                connection.execute("DELETE FROM delivery_assignments WHERE order_id = %s", (order_id,))
                connection.execute("DELETE FROM delivery_partners WHERE id = %s", (rider,))

        self.addCleanup(remove_rider)

    def delete_fixtures(self):
        with connect() as connection:
            connection.execute(
                "DELETE FROM payment_refunds USING payments "
                "WHERE payment_refunds.payment_id = payments.id AND payments.customer_id = ANY(%s)",
                (self.customer_ids,),
            )
            connection.execute("DELETE FROM payments WHERE customer_id = ANY(%s)", (self.customer_ids,))
            connection.execute("DELETE FROM cart_items WHERE customer_id = ANY(%s)", (self.customer_ids,))
            connection.execute("DELETE FROM carts WHERE customer_id = ANY(%s)", (self.customer_ids,))
            connection.execute(
                "DELETE FROM order_status_history USING orders "
                "WHERE order_status_history.order_id = orders.id AND orders.customer_id = ANY(%s)",
                (self.customer_ids,),
            )
            connection.execute(
                "DELETE FROM order_items USING orders "
                "WHERE order_items.order_id = orders.id AND orders.customer_id = ANY(%s)",
                (self.customer_ids,),
            )
            connection.execute("DELETE FROM orders WHERE customer_id = ANY(%s)", (self.customer_ids,))
            connection.execute("DELETE FROM menu_items WHERE restaurant_id = %s", (self.restaurant_id,))
            connection.execute("DELETE FROM restaurants WHERE id = %s", (self.restaurant_id,))
            connection.execute("DELETE FROM customers WHERE id = ANY(%s)", (self.customer_ids,))

    def order_payload(self, **overrides):
        return {
            "customer_id": self.customer_ids[0],
            "restaurant_id": self.restaurant_id,
            "items": [
                {"menu_item_id": self.item_ids[0], "quantity": 2},
                {"menu_item_id": self.item_ids[1], "quantity": 3},
            ],
            **overrides,
        }

    def place_order(self, **overrides):
        payload = self.order_payload(**overrides)
        response = self.client.post("/orders", json=payload, headers=self.customer_headers[payload["customer_id"]])
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def set_stocks(self, *stocks):
        with connect() as connection, connection.cursor() as cursor:
            cursor.executemany(
                "UPDATE menu_items SET stock = %s WHERE id = %s",
                zip(stocks, self.item_ids, strict=True),
            )

    def stocks(self):
        with connect() as connection:
            return [stock for (stock,) in connection.execute(
                "SELECT stock FROM menu_items WHERE id = ANY(%s) ORDER BY id", (self.item_ids,)
            ).fetchall()]

    @contextmanager
    def reject_write(self, table, condition):
        name = f"order_test_{uuid4().hex}"
        table_name, constraint = sql.Identifier(table), sql.Identifier(name)
        with connect() as connection:
            connection.execute(
                sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} CHECK ({}) NOT VALID")
                .format(table_name, constraint, condition)
            )
        try:
            yield name
        finally:
            with connect() as connection:
                connection.execute(sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(table_name, constraint))

    def concurrent_requests(self, lock_statement, lock_id, requests, *, headers=None):
        request_headers = [
            {**(self.status_headers(int(path.split("/")[2]), body["status"]) if path.endswith("/status")
                else self.customer_headers[self.customer_ids[0]]), **(headers or {})}
            for _, path, body in requests
        ]
        async def pool_pids():
            pool = app.state.db_pool
            async with pool.connection() as first, pool.connection() as second:
                return [first.info.backend_pid, second.info.backend_pid]

        async def send_requests():
            transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await asyncio.gather(*(
                    client.request(method, path, json=body, headers=credentials)
                    for (method, path, body), credentials in zip(requests, request_headers, strict=True)
                ))

        pids = self.client.portal.call(pool_pids)
        with ThreadPoolExecutor(max_workers=1) as executor:
            with connect() as blocker, connect() as monitor:
                monitor.autocommit = True
                blocker.execute("SET LOCAL lock_timeout = '3s'")
                blocker.execute(lock_statement, (lock_id,))
                pending = executor.submit(self.client.portal.call, send_requests)

                def both_waiting():
                    return monitor.execute(
                        "SELECT COUNT(*) FROM pg_stat_activity WHERE pid = ANY(%s) AND wait_event_type = 'Lock'",
                        (pids,),
                    ).fetchone()[0] == len(requests)

                self.assertTrue(wait_until(both_waiting), "Both requests must reach a database lock")
                releasing = perf_counter()
            responses = pending.result(timeout=5)
        return responses, pids, perf_counter() - releasing


class OrderIntegrationTests(OrderTestCase):
    def assert_concurrent_orders(self, payloads, *, successes, expected_sold, exhausted_item):
        async def send_orders():
            transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
                started = perf_counter()
                responses = await asyncio.gather(*(
                    client.post("/orders", json=body, headers=self.customer_headers[body["customer_id"]])
                    for body in payloads
                ))
                return responses, perf_counter() - started

        initial_stock = self.stocks()
        responses, elapsed = self.client.portal.call(send_orders)
        statuses = Counter(response.status_code for response in responses)
        expected_error = {"detail": f"Insufficient inventory for menu item {exhausted_item}"}
        unexpected = Counter(
            (response.status_code, response.text)
            for response in responses
            if response.status_code != 201
            and (response.status_code != 409 or response.json() != expected_error)
        )
        with connect() as connection:
            order_count = connection.execute(
                "SELECT COUNT(*) FROM orders WHERE customer_id = %s", (self.customer_ids[0],)
            ).fetchone()[0]
            sold = dict(connection.execute(
                "SELECT menu_item_id, SUM(quantity) FROM order_items "
                "WHERE menu_item_id = ANY(%s) GROUP BY menu_item_id",
                (self.item_ids,),
            ).fetchall())
        remaining = self.stocks()
        sold_counts = [sold.get(item_id, 0) for item_id in self.item_ids]
        oversold = sum(max(0, sold_count - stock) for stock, sold_count in zip(initial_stock, sold_counts))
        queued = app.state.db_pool.get_stats().get("requests_queued", 0)
        print(
            f"{len(payloads)} concurrent requests in {elapsed:.3f}s: HTTP {dict(sorted(statuses.items()))}, "
            f"{order_count} committed orders, sold {sold_counts}, stock {remaining}, "
            f"oversold {oversold}, pool waits {queued}, unexpected responses {dict(unexpected)}",
            flush=True,
        )
        self.assertFalse(unexpected)
        self.assertEqual(statuses, {201: successes, 409: len(payloads) - successes})
        self.assertEqual(order_count, successes)
        self.assertEqual(sold_counts, expected_sold)
        self.assertEqual(remaining, [stock - count for stock, count in zip(initial_stock, expected_sold)])
        self.assertEqual(oversold, 0)
        self.assertGreater(queued, 0, "Concurrent requests never had to wait for a connection")

    def test_concurrent_orders_do_not_oversell(self):
        self.set_stocks(10, 20)
        first_item = self.item_ids[0]
        payload = self.order_payload(items=[{"menu_item_id": first_item, "quantity": 1}])
        self.assert_concurrent_orders(
            [payload] * 100, successes=10, expected_sold=[10, 0], exhausted_item=first_item
        )

    def test_concurrent_overlapping_orders_lock_items_in_id_order(self):
        self.set_stocks(12, 7)
        items = [{"menu_item_id": item_id, "quantity": 1} for item_id in self.item_ids]
        payloads = [self.order_payload(items=items), self.order_payload(items=items[::-1])]
        self.assert_concurrent_orders(
            payloads * 20, successes=7, expected_sold=[7, 7], exhausted_item=self.item_ids[1]
        )

    def test_insufficient_stock_and_exact_stock_purchase(self):
        self.set_stocks(3, 20)
        item_id = self.item_ids[0]
        response = self.client.post(
            "/orders", json=self.order_payload(items=[{"menu_item_id": item_id, "quantity": 4}])
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"detail": f"Insufficient inventory for menu item {item_id}"})
        self.assertEqual(self.stocks(), [3, 20])
        self.assertEqual(self.client.get(f"/customers/{self.customer_ids[0]}/orders").json(), [])

        self.place_order(items=[{"menu_item_id": item_id, "quantity": 3}])
        menu = self.client.get(f"/restaurants/{self.restaurant_id}/menu")
        self.assertEqual(menu.status_code, 200)
        self.assertEqual([item["stock"] for item in menu.json()], [0, 20])

    def test_later_item_shortage_rolls_back_earlier_deduction(self):
        self.set_stocks(10, 2)
        response = self.client.post("/orders", json=self.order_payload())
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"detail": f"Insufficient inventory for menu item {self.item_ids[1]}"})
        self.assertEqual(self.stocks(), [10, 2])
        self.assertEqual(self.client.get(f"/customers/{self.customer_ids[0]}/orders").json(), [])

    def test_database_rejects_negative_stock(self):
        with self.assertRaises(CheckViolation):
            self.set_stocks(-1, 20)
        self.assertEqual(self.stocks(), [20, 20])

    def test_creates_and_retrieves_order_at_database_prices(self):
        payload = self.order_payload(total_price_paise=1)
        payload["items"][0]["unit_price_paise"] = 1
        response = self.client.post("/orders", json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        order = response.json()
        self.assertEqual(order["status"], "PLACED")
        self.assertEqual(order["customer_id"], self.customer_ids[0])
        self.assertEqual(order["restaurant_id"], self.restaurant_id)
        self.assertEqual(order["total_price_paise"], 40000)
        self.assertEqual(order["items"], [
            {"menu_item_id": self.item_ids[0], "quantity": 2, "unit_price_paise": 12500},
            {"menu_item_id": self.item_ids[1], "quantity": 3, "unit_price_paise": 5000},
        ])
        detail = self.client.get(f"/orders/{order['id']}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json(), order)

    def test_customer_orders_are_scoped_and_newest_first(self):
        path = f"/customers/{self.customer_ids[0]}/orders"
        empty = self.client.get(path)
        self.assertEqual((empty.status_code, empty.json()), (200, []))
        older = self.place_order()
        self.place_order(customer_id=self.customer_ids[1])
        newer = self.place_order()
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [
            {key: value for key, value in order.items() if key != "items"}
            for order in (newer, older)
        ])

    def test_menu_price_change_preserves_existing_order(self):
        original = self.place_order()
        with connect() as connection:
            connection.execute(
                "UPDATE menu_items SET price_paise = %s WHERE id = %s", (20000, self.item_ids[0])
            )
        updated = self.place_order()
        self.assertEqual(updated["total_price_paise"], 55000)
        self.assertEqual(updated["items"][0]["unit_price_paise"], 20000)
        detail = self.client.get(f"/orders/{original['id']}")
        self.assertEqual((detail.status_code, detail.json()), (200, original))

    def test_missing_customer_restaurant_and_order(self):
        for field, status, message in [
            ("customer_id", 403, "Customer identity does not match this request"),
            ("restaurant_id", 404, "Restaurant not found"),
        ]:
            with self.subTest(field=field):
                response = self.client.post("/orders", json=self.order_payload(**{field: MISSING_ID}))
                self.assertEqual((response.status_code, response.json()), (status, {"detail": message}))
        self.assertEqual(self.client.get(f"/orders/{MISSING_ID}").status_code, 404)
        self.assertEqual(self.client.get(f"/customers/{MISSING_ID}/orders").status_code, 403)

    def test_closed_restaurant(self):
        with connect() as connection:
            connection.execute("UPDATE restaurants SET is_open = FALSE WHERE id = %s", (self.restaurant_id,))
        response = self.client.post("/orders", json=self.order_payload())
        self.assertEqual((response.status_code, response.json()), (409, {"detail": "Restaurant is closed"}))

    def test_unavailable_menu_item(self):
        initial_stock = self.stocks()
        with connect() as connection:
            connection.execute("UPDATE menu_items SET is_available = FALSE WHERE id = %s", (self.item_ids[1],))
        response = self.client.post("/orders", json=self.order_payload())
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"detail": f"Menu item {self.item_ids[1]} is unavailable"})
        self.assertEqual(self.stocks(), initial_stock)

    def test_missing_menu_item_and_item_from_another_restaurant(self):
        with connect() as connection:
            foreign_item_id = connection.execute(
                "SELECT id FROM menu_items WHERE restaurant_id <> %s ORDER BY id LIMIT 1",
                (self.restaurant_id,),
            ).fetchone()[0]
        for item_id in (MISSING_ID, foreign_item_id):
            with self.subTest(item_id=item_id):
                items = self.order_payload()["items"]
                items[1]["menu_item_id"] = item_id
                response = self.client.post("/orders", json=self.order_payload(items=items))
                self.assertEqual(response.status_code, 422)

    def test_empty_duplicate_and_invalid_quantities(self):
        items = self.order_payload()["items"]
        invalid_items = [[], [items[0], items[0]]]
        invalid_items.extend([[{**items[0], "quantity": value}]
                              for value in (0, -1, 1.5, "2", True, 2**31)])
        for invalid in invalid_items:
            with self.subTest(items=invalid):
                response = self.client.post("/orders", json=self.order_payload(items=invalid))
                self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get(f"/customers/{self.customer_ids[0]}/orders").json(), [])

    def test_database_constraints_protect_order_items(self):
        order = self.place_order(items=self.order_payload()["items"][:1])
        probes = [
            (self.item_ids[0], 1, 1, UniqueViolation),
            (MISSING_ID, 1, 1, ForeignKeyViolation),
            (self.item_ids[1], 0, 1, CheckViolation),
            (self.item_ids[1], 1, -1, CheckViolation),
        ]
        for menu_item_id, quantity, price, error in probes:
            with self.subTest(error=error.__name__, quantity=quantity, price=price):
                with self.assertRaises(error), connect() as connection:
                    connection.execute(
                        "INSERT INTO order_items (order_id, menu_item_id, quantity, unit_price_paise) "
                        "VALUES (%s, %s, %s, %s)",
                        (order["id"], menu_item_id, quantity, price),
                    )

    def test_second_item_insert_failure_rolls_back_entire_order(self):
        initial_stock = self.stocks()
        constraint_name = f"order_test_{uuid4().hex}"
        constraint = sql.Identifier(constraint_name)
        with connect() as connection:
            connection.execute(
                sql.SQL("ALTER TABLE order_items ADD CONSTRAINT {} CHECK (menu_item_id <> {}) NOT VALID")
                .format(constraint, sql.Literal(self.item_ids[1]))
            )
        try:
            with self.assertRaises(CheckViolation) as failure:
                self.client.post("/orders", json=self.order_payload())
            self.assertEqual(failure.exception.diag.constraint_name, constraint_name)
            with connect() as connection:
                order_count = connection.execute(
                    "SELECT COUNT(*) FROM orders WHERE customer_id = %s", (self.customer_ids[0],)
                ).fetchone()[0]
                item_count = connection.execute(
                    "SELECT COUNT(*) FROM order_items WHERE menu_item_id = ANY(%s)", (self.item_ids,)
                ).fetchone()[0]
            self.assertEqual((order_count, item_count), (0, 0))
            self.assertEqual(self.stocks(), initial_stock)
        finally:
            with connect() as connection:
                connection.execute(sql.SQL("ALTER TABLE order_items DROP CONSTRAINT {}").format(constraint))
        self.assertEqual(self.place_order()["total_price_paise"], 40000)
