import asyncio
from contextlib import contextmanager
import unittest
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

from fastapi.testclient import TestClient
from psycopg.errors import DivisionByZero
from psycopg_pool import PoolClosed

from app.core.db import connect
from app.main import app


def wait_until(condition, timeout=4):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        result = condition()
        if result:
            return result
        sleep(0.02)
    return condition()


@contextmanager
def app_client():
    with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
        # These tests need every restaurant read to reach PostgreSQL.
        app.state.redis_client = None
        yield client


async def checkout_pid(pool):
    async with pool.connection() as connection:
        return connection.info.backend_pid


def blocked_pids(monitor, relation, blocking_pid):
    rows = monitor.execute(
        """
        SELECT pid FROM pg_locks
        WHERE relation = %s::regclass AND NOT granted
          AND %s = ANY(pg_blocking_pids(pid))
        ORDER BY pid
        """,
        (relation, blocking_pid),
    ).fetchall()
    return [pid for (pid,) in rows]


class PoolIntegrationTests(unittest.TestCase):
    def test_lifespan_prewarms_reuses_and_closes_connections(self):
        with app_client() as client:
            pool = app.state.db_pool
            self.assertEqual(pool.get_stats()["pool_available"], 2)

            async def initial_backend_pids():
                async with pool.connection() as first, pool.connection() as second:
                    return {first.info.backend_pid, second.info.backend_pid}

            initial_pids = client.portal.call(initial_backend_pids)
            self.assertEqual(len(initial_pids), 2)

            reused_pids = []
            for _ in range(4):
                self.assertEqual(client.get("/restaurants").status_code, 200)
                reused_pids.append(client.portal.call(checkout_pid, pool))
            self.assertTrue(set(reused_pids) <= initial_pids)
            self.assertEqual(pool.get_stats()["connections_num"], 2)

        self.assertTrue(pool.closed)
        with self.assertRaises(PoolClosed):
            asyncio.run(checkout_pid(pool), loop_factory=asyncio.SelectorEventLoop)
        with connect() as monitor:
            monitor.autocommit = True

            def backends_closed():
                return not monitor.execute(
                    "SELECT pid FROM pg_stat_activity WHERE pid = ANY(%s)", (list(initial_pids),)
                ).fetchall()

            self.assertTrue(wait_until(backends_closed), "Pooled backends survived shutdown")
        print(f"Startup PIDs {sorted(initial_pids)}; subsequent checkouts {reused_pids}; both closed", flush=True)

    def test_pool_rolls_back_on_exception_and_commits_on_success(self):
        with app_client() as client:
            pool = app.state.db_pool

            async def check_transactions():
                # Hold one connection so the other must be returned and reused.
                async with pool.connection():
                    with self.assertRaises(DivisionByZero):
                        async with pool.connection() as connection:
                            pid = connection.info.backend_pid
                            await connection.execute("CREATE TEMP TABLE pool_probe (value int)")
                            await connection.execute("SELECT 1 / 0")
                    async with pool.connection() as connection:
                        self.assertEqual(connection.info.backend_pid, pid)
                        cursor = await connection.execute("SELECT to_regclass('pg_temp.pool_probe')")
                        self.assertEqual(await cursor.fetchone(), (None,))
                        await connection.execute("CREATE TEMP TABLE pool_probe (value int)")
                        await connection.execute("INSERT INTO pool_probe VALUES (1)")
                    async with pool.connection() as connection:
                        self.assertEqual(connection.info.backend_pid, pid)
                        cursor = await connection.execute("SELECT value FROM pool_probe")
                        self.assertEqual(await cursor.fetchall(), [(1,)])
                return pid

            pid = client.portal.call(check_transactions)
            self.assertEqual(pool.get_stats()["pool_available"], 2)
        print(f"Backend PID {pid} was returned, rolled back, and reused for a committed transaction", flush=True)

    def test_concurrent_requests_stop_at_capacity_and_timeout(self):
        with app_client() as client, ThreadPoolExecutor(max_workers=10) as executor:
            pool = app.state.db_pool
            with connect() as blocker, connect() as monitor:
                monitor.autocommit = True
                blocker.execute("SET LOCAL lock_timeout = '3s'")
                blocker.execute("LOCK TABLE restaurants IN ACCESS EXCLUSIVE MODE")
                blocking_pid = blocker.info.backend_pid
                requests = [executor.submit(client.get, "/restaurants") for _ in range(10)]

                def saturated_pids():
                    pids = blocked_pids(monitor, "restaurants", blocking_pid)
                    return pids if len(pids) == 10 else []

                pids = wait_until(saturated_pids)
                self.assertEqual(len(set(pids)), 10, "Ten requests must reach PostgreSQL")
                self.assertEqual(pool.get_stats()["pool_available"], 0)
                started = monotonic()
                response = client.get("/restaurants")
                elapsed = monotonic() - started
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), {"detail": "Database connection unavailable"})
                self.assertGreaterEqual(elapsed, 4.9)
                self.assertEqual(pool.get_stats()["pool_size"], 10)
                self.assertEqual(pool.get_stats()["connections_num"], 10)
                self.assertEqual(saturated_pids(), pids)

            self.assertEqual([request.result(timeout=5).status_code for request in requests], [200] * 10)
            self.assertEqual(pool.get_stats()["pool_available"], 10)
        print(f"Ten blocked PostgreSQL PIDs {pids}; request 11 returned 503 after {elapsed:.2f}s", flush=True)

    def test_slow_menu_does_not_block_unrelated_requests(self):
        with app_client() as client, ThreadPoolExecutor(max_workers=2) as executor:
            with connect() as blocker, connect() as monitor:
                monitor.autocommit = True
                blocker.execute("SET LOCAL lock_timeout = '3s'")
                blocker.execute("LOCK TABLE menu_items IN ACCESS EXCLUSIVE MODE")
                slow_menu = executor.submit(client.get, "/restaurants/1/menu")
                self.assertTrue(
                    wait_until(lambda: blocked_pids(monitor, "menu_items", blocker.info.backend_pid)),
                    "Menu query never reached the database lock",
                )
                started = monotonic()
                unrelated = executor.submit(client.get, "/restaurants/1").result(timeout=3)
                self.assertEqual(unrelated.status_code, 200)
                self.assertEqual(unrelated.json()["id"], 1)
                health = executor.submit(client.get, "/health").result(timeout=3)
                self.assertEqual(health.json(), {"status": "ok"})
                self.assertFalse(slow_menu.done(), "Menu request finished before the lock was released")
                elapsed = monotonic() - started

            self.assertEqual(slow_menu.result(timeout=5).status_code, 200)
        print(f"Restaurant detail and health completed in {elapsed:.3f}s while the menu was blocked", flush=True)
