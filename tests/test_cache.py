import asyncio
import json
import os
import unittest
from collections import Counter
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx2
from pydantic import TypeAdapter
from psycopg import OperationalError, sql
from psycopg.errors import CheckViolation
from redis.exceptions import ConnectionError as RedisConnectionError, ResponseError

from app.services import restaurants
from app.core.cache import NEGATIVE_CACHE_MARKER, get_or_load, logger
from app.core.db import connect
from app.main import app
from tests.test_orders import OrderTestCase
from tests.test_pool import wait_until


def cache_test_environment(ttl):
    return patch.dict(os.environ, {
        "REDIS_URL": os.getenv("DISPATCH_TEST_REDIS_URL", "redis://127.0.0.1:56379/15"),
        "REDIS_CACHE_TTL_SECONDS": str(ttl),
        "REDIS_CACHE_NEGATIVE_TTL_SECONDS": "10",
        "REDIS_CACHE_TTL_JITTER_SECONDS": "0",
    })


class CacheIntegrationTests(unittest.TestCase):
    def setUp(self):
        with connect() as connection:
            self.restaurant_id = connection.execute(
                "INSERT INTO restaurants (name, cuisine) VALUES (%s, %s) RETURNING id",
                (f"Cache test {uuid4().hex}", "Indian"),
            ).fetchone()[0]
            connection.execute(
                "INSERT INTO menu_items (restaurant_id, name, price_paise) VALUES (%s, %s, %s)",
                (self.restaurant_id, "Cache test item", 12000),
            )
        self.addCleanup(self.delete_restaurant)
        self.enterContext(cache_test_environment(ttl=2))
        self.client = self.enterContext(
            TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop})
        )
        self.redis = app.state.redis_client
        self.call = self.client.portal.call
        self.detail_path = f"/restaurants/{self.restaurant_id}"
        self.detail_key = f"dispatch:restaurants:{self.restaurant_id}"
        self.keys = ("dispatch:restaurants:list", self.detail_key, f"{self.detail_key}:menu")
        self.call(self.redis.ping)
        self.call(self.redis.delete, *self.keys)
        self.addCleanup(self.call, self.redis.delete, *self.keys)

    def delete_restaurant(self):
        with connect() as connection:
            connection.execute("DELETE FROM menu_items WHERE restaurant_id = %s", (self.restaurant_id,))
            connection.execute("DELETE FROM restaurants WHERE id = %s", (self.restaurant_id,))

    def test_cold_and_warm_routes_match_postgresql_and_warm_reads_skip_it(self):
        cases = [
            ("/restaurants", self.keys[0], "list_restaurants"),
            (self.detail_path, self.detail_key, "get_restaurant"),
            (f"{self.detail_path}/menu", self.keys[2], "get_menu"),
        ]
        for path, key, query_name in cases:
            with self.subTest(path=path):
                with patch.object(app.state, "redis_client", None):
                    uncached = self.client.get(path)
                with patch.object(restaurants, query_name, wraps=getattr(restaurants, query_name)) as query:
                    with self.assertLogs(logger, "INFO") as observed:
                        cold = self.client.get(path)
                        self.assertEqual(query.await_count, 1)
                        warm = self.client.get(path)
                        self.assertEqual(query.await_count, 1)
                self.assertEqual((uncached.status_code, cold.status_code, warm.status_code), (200, 200, 200))
                self.assertEqual(uncached.content, cold.content)
                self.assertEqual(cold.content, warm.content)
                self.assertEqual(json.loads(self.call(self.redis.get, key)), cold.json())
                self.assertEqual(observed.output, [
                    f"INFO:{logger.name}:Cache miss for {key}",
                    f"INFO:{logger.name}:Cache hit for {key}",
                ])
                print(f"{path} matched byte-for-byte across all three reads; warm PostgreSQL calls 0", flush=True)

    def test_ttl_expires_and_the_next_request_repopulates(self):
        first = self.client.get(self.detail_path)
        self.assertEqual(first.status_code, 200)
        ttl = self.call(self.redis.ttl, self.detail_key)
        self.assertIn(ttl, (1, 2))
        with connect() as connection:
            connection.execute("UPDATE restaurants SET name = %s WHERE id = %s", ("Changed name", self.restaurant_id))
        self.assertTrue(wait_until(lambda: self.call(self.redis.exists, self.detail_key) == 0, timeout=5))
        expired = self.call(self.redis.ttl, self.detail_key)
        self.assertEqual(expired, -2)
        with self.assertLogs(logger, "INFO") as observed:
            fresh = self.client.get(self.detail_path)
        self.assertIn(f"Cache miss for {self.detail_key}", observed.output[0])
        self.assertEqual(fresh.status_code, 200)
        self.assertNotEqual(fresh.json()["name"], first.json()["name"])
        self.assertEqual(fresh.json()["name"], "Changed name")
        repopulated = self.call(self.redis.ttl, self.detail_key)
        self.assertIn(repopulated, (1, 2))
        print(f"Observed TTL {ttl}, then {expired}, then {repopulated} after repopulation", flush=True)

    def test_nonexistent_restaurant_uses_negative_cache(self):
        missing_id = 2**63 - 1
        for suffix, query_name in (("", "get_restaurant"), ("/menu", "get_menu")):
            key = f"dispatch:restaurants:{missing_id}{suffix.replace('/', ':')}"
            path = f"/restaurants/{missing_id}{suffix}"
            self.addCleanup(self.call, self.redis.delete, key)
            with self.subTest(path=path):
                with patch.object(restaurants, query_name, wraps=getattr(restaurants, query_name)) as query:
                    cold = self.client.get(path)
                    with self.assertLogs(logger, "INFO") as observed:
                        warm = self.client.get(path)
                    query.assert_awaited_once()
                for response in (cold, warm):
                    self.assertEqual((response.status_code, response.json()), (404, {"detail": "Restaurant not found"}))
                self.assertIn(f"Negative cache hit for {key}", observed.output[0])
                self.assertEqual(self.call(self.redis.get, key), NEGATIVE_CACHE_MARKER)
                self.assertIn(self.call(self.redis.ttl, key), (9, 10))

    def test_concurrent_missing_reads_populate_each_key_once(self):
        missing_id = 2**63 - 2
        key = f"dispatch:restaurants:{missing_id}"
        self.addCleanup(self.call, self.redis.delete, key, f"{key}:menu")
        urls = [f"/restaurants/{missing_id}", f"/restaurants/{missing_id}/menu"]
        detail, menu = restaurants.get_restaurant, restaurants.get_menu

        async def slow_detail(*args):
            await asyncio.sleep(0.25)
            return await detail(*args)

        async def slow_menu(*args):
            await asyncio.sleep(0.25)
            return await menu(*args)

        async def burst():
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://testserver") as client:
                return await asyncio.gather(*(client.get(path) for path in urls for _ in range(24)))

        with (patch.object(restaurants, "get_restaurant", side_effect=slow_detail) as detail_query,
              patch.object(restaurants, "get_menu", side_effect=slow_menu) as menu_query):
            responses = self.call(burst)
            detail_query.assert_awaited_once()
            menu_query.assert_awaited_once()
        self.assertEqual(Counter(response.status_code for response in responses), {404: 48})
        self.assertEqual(self.call(self.redis.mget, key, f"{key}:menu"), [NEGATIVE_CACHE_MARKER] * 2)
        print("48 concurrent 404 responses, 1 PostgreSQL retrieval per key", flush=True)

    def test_negative_entries_expire_and_new_restaurant_becomes_visible(self):
        missing_id = -(2**62 + self.restaurant_id)
        key = f"dispatch:restaurants:{missing_id}"
        self.addCleanup(self.call, self.redis.delete, key, f"{key}:menu")
        app.state.cache_negative_ttl = 3
        path = f"/restaurants/{missing_id}"
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.get(f"{path}/menu").status_code, 404)
        initial = self.call(self.redis.ttl, key)
        self.assertIn(initial, (2, 3))
        with connect() as connection:
            connection.execute(
                "INSERT INTO restaurants (id, name, cuisine) OVERRIDING SYSTEM VALUE VALUES (%s, %s, %s)",
                (missing_id, "Newly available cache fixture", "Indian"),
            )

        def delete_new_restaurant():
            with connect() as connection:
                connection.execute("DELETE FROM restaurants WHERE id = %s", (missing_id,))

        self.addCleanup(delete_new_restaurant)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertTrue(wait_until(lambda: self.call(self.redis.exists, key, f"{key}:menu") == 0, timeout=6))
        expired = self.call(self.redis.ttl, key)
        self.assertEqual(expired, -2)
        detail = self.client.get(path)
        menu = self.client.get(f"{path}/menu")
        self.assertEqual((detail.status_code, detail.json()["id"]), (200, missing_id))
        self.assertEqual((menu.status_code, menu.json()), (200, []))
        print(f"Negative TTL {initial} -> {expired}, then new restaurant and empty menu returned 200", flush=True)

    def test_positive_ttl_distribution_and_independent_negative_ttl(self):
        keys = [f"{self.detail_key}:jitter:{index}" for index in range(40)]
        missing_id = 2**63 - 3
        missing_key = f"dispatch:restaurants:{missing_id}"
        self.addCleanup(self.call, self.redis.delete, *keys, missing_key)
        adapter = TypeAdapter(list[int])

        async def load():
            return [1]

        async def sample_ttls():
            values = []
            for key in keys:
                await get_or_load(self.redis, key, adapter, load, ttl=60, jitter=10)
                values.append(await self.redis.ttl(key))
            return values

        values = self.call(sample_ttls)
        self.assertTrue(all(50 <= ttl <= 70 for ttl in values), values)
        self.assertGreater(len(set(values)), 1)
        app.state.cache_ttl_jitter = 10
        with patch("app.core.cache.randint", side_effect=AssertionError("Negative TTL must skip jitter")):
            self.assertEqual(self.client.get(f"/restaurants/{missing_id}").status_code, 404)
        negative_ttl = self.call(self.redis.ttl, missing_key)
        self.assertIn(negative_ttl, (9, 10))
        print(f"Positive TTL histogram {dict(sorted(Counter(values).items()))}, negative TTL {negative_ttl}", flush=True)

    def test_jittered_ttl_is_clamped_to_one_second(self):
        app.state.cache_ttl = 1
        app.state.cache_ttl_jitter = 10
        with patch("app.core.cache.randint", return_value=-10):
            self.assertEqual(self.client.get(self.detail_path).status_code, 200)
        self.assertIn(self.call(self.redis.ttl, self.detail_key), (0, 1))

    def test_existing_restaurant_empty_menu_can_be_cached(self):
        with connect() as connection:
            connection.execute("DELETE FROM menu_items WHERE restaurant_id = %s", (self.restaurant_id,))
        path = f"{self.detail_path}/menu"
        with patch.object(restaurants, "get_menu", wraps=restaurants.get_menu) as query:
            for _ in range(2):
                response = self.client.get(path)
                self.assertEqual((response.status_code, response.json()), (200, []))
            query.assert_awaited_once()
        self.assertEqual(self.call(self.redis.get, self.keys[2]), "[]")

    def test_failed_redis_write_still_returns_postgresql_response(self):
        real_set = self.redis.set

        async def fail_payload_write(key, *args, **kwargs):
            if key == self.detail_key:
                raise ResponseError("forced write failure")
            return await real_set(key, *args, **kwargs)

        with patch.object(self.redis, "set", new_callable=AsyncMock, side_effect=fail_payload_write) as write:
            with self.assertLogs(logger, "WARNING") as observed:
                response = self.client.get(self.detail_path)
            self.assertEqual([call.args[0] for call in write.await_args_list], [f"{self.detail_key}:lock", self.detail_key])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], self.restaurant_id)
        self.assertEqual(self.call(self.redis.exists, self.detail_key), 0)
        self.assertIn(f"Cache write failed for {self.detail_key}", observed.output[0])
        print("Injected Redis SET error returned HTTP 200", flush=True)

    def test_invalid_cache_content_falls_back_and_is_replaced(self):
        self.call(self.redis.set, self.detail_key, "invalid JSON")
        with self.assertLogs(logger, "WARNING") as observed:
            response = self.client.get(self.detail_path)
        self.assertIn(f"Invalid cached response for {self.detail_key}", observed.output[0])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(self.call(self.redis.get, self.detail_key)), response.json())

    def test_postgresql_errors_are_not_swallowed(self):
        with patch.object(restaurants, "get_restaurant", side_effect=OperationalError("forced PostgreSQL failure")):
            with self.assertRaisesRegex(OperationalError, "forced PostgreSQL failure"):
                self.client.get(self.detail_path)
        self.assertEqual(self.call(self.redis.exists, self.detail_key), 0)


class MenuInvalidationTests(OrderTestCase):
    def setUp(self):
        self.enterContext(cache_test_environment(ttl=60))
        super().setUp()
        self.redis = app.state.redis_client
        self.call = self.client.portal.call
        self.menu_path = f"/restaurants/{self.restaurant_id}/menu"
        self.menu_key = f"dispatch:restaurants:{self.restaurant_id}:menu"
        self.cart_path = f"/customers/{self.customer_ids[0]}/cart"
        self.call(self.redis.ping)
        self.addCleanup(self.call, self.redis.delete, self.menu_key)

    def menu_stocks(self):
        response = self.client.get(self.menu_path)
        self.assertEqual(response.status_code, 200, response.text)
        return [item["stock"] for item in response.json()]

    def assert_menu_refetched(self, expected_stocks):
        self.assertEqual(self.call(self.redis.exists, self.menu_key), 0)
        self.assertEqual(self.menu_stocks(), expected_stocks)
        cached = json.loads(self.call(self.redis.get, self.menu_key))
        self.assertEqual([item["stock"] for item in cached], expected_stocks)

    def fill_cart(self):
        items = self.order_payload()["items"]
        for item in items:
            response = self.client.post(f"{self.cart_path}/items", json=item)
            self.assertEqual(response.status_code, 200, response.text)
        return items

    def checkout(self, outcome="SUCCESS"):
        return self.client.post(f"{self.cart_path}/checkout", json={"payment_outcome": outcome})

    def change_status(self, order_id, expected, status):
        return self.client.patch(
            f"/orders/{order_id}/status", json={"expected_status": expected, "status": status},
            headers=self.status_headers(order_id, status),
        )

    def test_direct_placement_refreshes_only_the_affected_restaurant_menu(self):
        self.assertEqual(self.menu_stocks(), [20, 20])
        with connect() as connection:
            other_id = connection.execute(
                "SELECT id FROM restaurants WHERE id <> %s ORDER BY id LIMIT 1", (self.restaurant_id,)
            ).fetchone()[0]
        other_entries = {
            "dispatch:restaurants:list": "/restaurants",
            f"dispatch:restaurants:{self.restaurant_id}": f"/restaurants/{self.restaurant_id}",
            f"dispatch:restaurants:{other_id}:menu": f"/restaurants/{other_id}/menu",
        }
        self.addCleanup(self.call, self.redis.delete, *other_entries)
        for path in other_entries.values():
            self.assertEqual(self.client.get(path).status_code, 200)
        before = {key: self.call(self.redis.get, key) for key in other_entries}
        self.assertTrue(all(value is not None for value in before.values()))

        self.place_order()
        self.assert_menu_refetched([18, 17])
        self.assertEqual({key: self.call(self.redis.get, key) for key in other_entries}, before)
        print("Direct placement refreshed stock to [18, 17] and preserved all three unrelated entries", flush=True)

    def test_checkout_invalidates_the_menu_after_purchase(self):
        self.assertEqual(self.menu_stocks(), [20, 20])
        cached = self.call(self.redis.get, self.menu_key)
        self.fill_cart()
        self.assertEqual(self.call(self.redis.get, self.menu_key), cached)
        response = self.checkout()
        self.assertEqual(response.status_code, 201, response.text)
        self.assert_menu_refetched([18, 17])
        print("Paid checkout refreshed stock to [18, 17]", flush=True)

    def test_cancellation_refreshes_restored_stock_and_acceptance_leaves_cache_intact(self):
        self.fill_cart()
        response = self.checkout()
        self.assertEqual(response.status_code, 201, response.text)
        order_id = response.json()["order"]["id"]
        self.assertEqual(self.menu_stocks(), [18, 17])
        cached = self.call(self.redis.get, self.menu_key)
        self.assertEqual(self.change_status(order_id, "PLACED", "ACCEPTED").status_code, 200)
        self.assertEqual(self.call(self.redis.get, self.menu_key), cached)

        self.assertEqual(self.change_status(order_id, "ACCEPTED", "CANCELLED").status_code, 200)
        self.assert_menu_refetched([20, 20])
        print("Cancellation refreshed stock to [20, 20]", flush=True)

    def test_order_and_checkout_rollbacks_and_declines_leave_the_menu_cached(self):
        self.assertEqual(self.menu_stocks(), [20, 20])
        cached = self.call(self.redis.get, self.menu_key)
        self.fill_cart()
        condition = sql.SQL("menu_item_id <> {}").format(sql.Literal(self.item_ids[1]))
        with self.reject_write("order_items", condition) as name:
            with self.assertRaises(CheckViolation) as direct:
                self.client.post("/orders", json=self.order_payload())
            self.assertEqual(direct.exception.diag.constraint_name, name)
            with self.assertRaises(CheckViolation) as checkout:
                self.checkout()
            self.assertEqual(checkout.exception.diag.constraint_name, name)

        self.assertEqual(self.checkout("FAILURE").status_code, 402)
        self.assertEqual(self.call(self.redis.get, self.menu_key), cached)
        self.assertEqual(self.stocks(), [20, 20])

    def test_cancel_rollback_leaves_the_menu_cached(self):
        order_id = self.place_order()["id"]
        self.assertEqual(self.menu_stocks(), [18, 17])
        cached = self.call(self.redis.get, self.menu_key)
        condition = sql.SQL("order_id <> {} OR status <> 'CANCELLED'").format(sql.Literal(order_id))
        with self.reject_write("order_status_history", condition) as name:
            with self.assertRaises(CheckViolation) as failure:
                self.change_status(order_id, "PLACED", "CANCELLED")
            self.assertEqual(failure.exception.diag.constraint_name, name)
        self.assertEqual(self.call(self.redis.get, self.menu_key), cached)
        self.assertEqual(self.stocks(), [18, 17])

    def test_delete_failure_preserves_commit_and_ttl_recovers_the_cache(self):
        app.state.cache_ttl = 3
        self.assertEqual(self.menu_stocks(), [20, 20])
        initial_ttl = self.call(self.redis.ttl, self.menu_key)

        def fail_after_commit(key):
            self.assertEqual(key, self.menu_key)
            self.assertEqual(self.stocks(), [18, 17])
            raise RedisConnectionError("forced deletion failure")

        with patch.object(self.redis, "delete", new_callable=AsyncMock, side_effect=fail_after_commit) as delete:
            with self.assertLogs(logger, "WARNING") as observed:
                self.place_order()
            delete.assert_awaited_once_with(self.menu_key)
        self.assertIn(f"Cache invalidation failed for {self.menu_key}", observed.output[0])
        self.assertEqual(self.menu_stocks(), [20, 20])
        self.assertTrue(wait_until(lambda: self.call(self.redis.exists, self.menu_key) == 0, timeout=6))
        expired_ttl = self.call(self.redis.ttl, self.menu_key)
        self.assertEqual(expired_ttl, -2)
        self.assert_menu_refetched([18, 17])
        fresh_ttl = self.call(self.redis.ttl, self.menu_key)
        print(f"Failed DEL returned HTTP 201 after commit. TTL {initial_ttl} -> {expired_ttl} -> {fresh_ttl}", flush=True)
