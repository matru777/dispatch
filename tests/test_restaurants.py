import json
import os
import unittest
from contextlib import closing
from datetime import datetime
from http.client import HTTPConnection
from uuid import uuid4

from psycopg.rows import dict_row

from app.core.db import connect


def get_json(path: str):
    port = int(os.environ.get("DISPATCH_TEST_PORT", "8000"))
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, json.loads(response.read())


def delete_test_restaurant(restaurant_id: int, name: str) -> None:
    with connect() as connection:
        connection.execute(
            "DELETE FROM restaurants WHERE id = %s AND name = %s",
            (restaurant_id, name),
        )


class RestaurantIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT id FROM restaurants ORDER BY id")
            cls.restaurant_ids = [row["id"] for row in cursor.fetchall()]
            cursor.execute(
                """
                SELECT id, name, cuisine, is_open, created_at
                FROM restaurants
                WHERE name = %s
                """,
                ("Monsoon Tiffin Room",),
            )
            cls.restaurant = cursor.fetchone()
            if cls.restaurant is None:
                raise RuntimeError("Run python -m database.setup_db before running the integration tests")
            cls.restaurant_path = f"/restaurants/{cls.restaurant['id']}"
            cursor.execute(
                "SELECT * FROM menu_items WHERE restaurant_id = %s ORDER BY id",
                (cls.restaurant["id"],),
            )
            cls.menu = cursor.fetchall()
        cls.missing_path = f"/restaurants/{max(cls.restaurant_ids) + 1}"

    def test_health(self):
        self.assertEqual(get_json("/health"), (200, {"status": "ok"}))

    def test_list_restaurants_in_id_order(self):
        status, rows = get_json("/restaurants")
        self.assertEqual(status, 200)
        self.assertEqual([row["id"] for row in rows], self.restaurant_ids)

    def test_restaurant_detail(self):
        status, row = get_json(self.restaurant_path)
        self.assertEqual(status, 200)
        row["created_at"] = datetime.fromisoformat(row["created_at"])
        self.assertEqual(row, self.restaurant)

    def test_missing_restaurant(self):
        self.assertEqual(get_json(self.missing_path), (404, {"detail": "Restaurant not found"}))

    def test_menu_for_restaurant_in_id_order(self):
        self.assertTrue(self.menu, "Expected seeded menu items")
        self.assertEqual(get_json(f"{self.restaurant_path}/menu"), (200, self.menu))

    def test_menu_for_missing_restaurant(self):
        self.assertEqual(
            get_json(f"{self.missing_path}/menu"), (404, {"detail": "Restaurant not found"})
        )

    def test_empty_menu_for_existing_restaurant(self):
        token = uuid4()
        name = f"Integration fixture {token}"
        # Supply a negative ID so this temporary row leaves the identity sequence alone.
        restaurant_id = -(token.int % (2**62) + 1)
        with connect() as connection:
            connection.execute(
                "INSERT INTO restaurants (id, name, cuisine) "
                "OVERRIDING SYSTEM VALUE VALUES (%s, %s, %s)",
                (restaurant_id, name, "Indian"),
            )
        self.addCleanup(delete_test_restaurant, restaurant_id, name)
        self.assertEqual(get_json(f"/restaurants/{restaurant_id}/menu"), (200, []))

    def test_invalid_restaurant_id(self):
        status, _ = get_json("/restaurants/not-an-integer")
        self.assertEqual(status, 422)
